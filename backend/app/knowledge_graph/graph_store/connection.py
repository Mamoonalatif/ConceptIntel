"""Neo4j connection handling for Neo4jService: lazy connect, rate-limited reconnect,
session access and the generic `query` helper every other graph operation goes through."""
import re
import os
import time
import logging
from typing import Dict, Any

import certifi
from neo4j import GraphDatabase

from app.config import settings

# Point the TLS stack at certifi CA certificates so the Neo4j Aura (neo4j+s://) connection verifies.
os.environ["SSL_CERT_FILE"] = certifi.where()

logger = logging.getLogger("conceptintel.graph")

# Whole-catalog graph reads cached for a short time: {catalog_id: (monotonic_time, graph)}. Cleared on any write.
GRAPH_CACHE: dict = {}
_WRITE_CYPHER = re.compile(r'\b(CREATE|MERGE|SET|DELETE|REMOVE|DETACH)\b', re.I)


# How long to wait before retrying a failed Neo4j connection. Long enough that a
# genuinely-down database doesn't add a connection attempt's latency to every
# single request; short enough that the app notices within a reasonable window
# once Neo4j (an Aura free-tier instance in this deployment, which pauses itself
# after inactivity) comes back online.
NEO4J_RECONNECT_COOLDOWN_SECONDS = 30


class Neo4jConnectionMixin:
    """Connection lifecycle + query helpers (the connection half of Neo4jService, see
    app/knowledge_graph/services.py)."""

    def __init__(self):
        self.driver = None
        self._last_connect_attempt = 0.0
        # Deliberately does NOT call self._connect() here. This class is
        # constructed as a module-level singleton (see `neo4j_service` below),
        # which means __init__ runs at IMPORT time - i.e. during backend startup,
        # before the app can serve a single request. Connecting here used to block
        # startup for ~20s whenever the Aura free-tier instance was paused
        # (measured directly), on every request the app makes... including every
        # `--reload` during local dev. That 20s was being paid on EVERY backend
        # start regardless of whether the request that follows even touches the
        # knowledge graph (most don't - course lists, enrollments, dashboards).
        # _ensure_connected() below is already called at the top of every real
        # graph operation (get_session/query), so the connection now happens
        # lazily on the first actual graph request instead - the cost moves to
        # where it's actually needed, and unrelated pages stop paying for it.

    def _connect(self) -> None:
        """(Re)attempts the connection. Safe to call more than once - records the
        attempt time regardless of outcome so _ensure_connected() below can rate-
        limit retries."""
        self._last_connect_attempt = time.monotonic()
        try:
            driver = GraphDatabase.driver(
                settings.NEO4J_URI,
                auth=(settings.NEO4J_USERNAME, settings.NEO4J_PASSWORD)
            )
            driver.verify_connectivity()
            # Only published after connectivity is confirmed. Assigning self.driver
            # first (as this previously did) left a live-looking driver behind when
            # verify_connectivity() raised, so every `if not self.driver` guard in
            # this class silently never fired: instead of degrading to the mock
            # graph / empty result the guards promise, each call reached
            # driver.session() and raised ServiceUnavailable out of the request.
            self.driver = driver
            logger.info("Successfully connected to Neo4j database")
        except Exception as e:
            logger.error(f"Failed to connect to Neo4j database: {str(e)}")
            self.driver = None

    def _ensure_connected(self) -> None:
        """This service is a module-level singleton, constructed once when the app
        starts - so __init__ only ever gets ONE chance to connect. If Neo4j (an
        Aura free-tier instance in this deployment) happened to be paused at that
        moment, self.driver stayed None for the rest of the process's life, and
        every graph call silently fell back to get_mock_graph_data()/an empty
        result FOREVER, even after Neo4j came back online and a fresh connection
        would have succeeded - confirmed live: a course's Concept Graph page kept
        showing an unrelated placeholder graph long after the Aura instance had
        actually resumed, because this service never got a second chance to
        connect. Called at the top of every query so a resumed database is
        noticed within NEO4J_RECONNECT_COOLDOWN_SECONDS instead of requiring a
        manual backend restart."""
        if self.driver is not None:
            return
        if time.monotonic() - self._last_connect_attempt < NEO4J_RECONNECT_COOLDOWN_SECONDS:
            return
        self._connect()

    def is_available(self) -> bool:
        """True when a connection exists or can be made right now (retries are rate-limited)."""
        self._ensure_connected()
        return self.driver is not None

    def close(self):
        """Closes the underlying driver connection if one is open."""
        if self.driver:
            self.driver.close()

    def get_session(self):
        """Returns a new Neo4j session, raising ConnectionError if the database is unreachable."""
        self._ensure_connected()
        if not self.driver:
            raise ConnectionError("Neo4j database connection is not available.")
        return self.driver.session()

    def query(self, query_str: str, parameters: Dict[str, Any] = None, raise_on_error: bool = False):
        """Execute a general Cypher query. With raise_on_error=True an unavailable
        database raises ConnectionError instead of returning [] - callers that must
        tell "no data" apart from "couldn't reach Neo4j" (the graph view) use this."""
        self._ensure_connected()
        if not self.driver:
            if raise_on_error:
                raise ConnectionError("Neo4j database connection is not available.")
            logger.warning("Neo4j not connected. Mocking query execution.")
            return []
        try:
            try:
                with self.get_session() as session:
                    result = session.run(query_str, parameters or {})
                    rows = [record.data() for record in result]
            except Exception as first:
                # Aura sometimes fails one routing lookup ("Unable to retrieve routing information") or hands out a
                # connection that went idle, and the very next attempt works. Retry once on a fresh connection
                # before giving up, for reads only (a write could already have been applied).
                if _WRITE_CYPHER.search(query_str) or type(first).__name__ not in ("ServiceUnavailable", "SessionExpired"):
                    raise
                logger.warning("Neo4j %s on first try - reconnecting and retrying once.", type(first).__name__)
                self.driver = None
                self._connect()
                if not self.driver:
                    raise
                with self.get_session() as session:
                    result = session.run(query_str, parameters or {})
                    rows = [record.data() for record in result]
            if _WRITE_CYPHER.search(query_str):
                # Any write makes the cached whole-graph reads stale - drop them all (see catalog_reads).
                GRAPH_CACHE.clear()
                from app.core.cache import cache
                cache.delete_prefix("graph:")
            return rows
        except Exception as e:
            # _ensure_connected() only helps when self.driver is already None - it
            # does nothing for a driver that connected fine at some point but has
            # since gone stale (e.g. this deployment's Neo4j Aura free-tier
            # instance auto-pausing after sitting idle). Without this, that first
            # query after a pause raised an uncaught neo4j exception straight out
            # of every caller as a 500, instead of the graceful mock-data/empty-
            # result fallback every caller already codes for via `if not
            # self.driver`. Clearing self.driver here routes this exact failure
            # into that same fallback immediately, and makes the NEXT call retry
            # the connection (cooldown already elapsed, since it's timed from the
            # original successful connect) instead of waiting on a process
            # restart.
            logger.error(f"Neo4j query failed ({type(e).__name__}: {e}) - marking connection dead for reconnect.")
            self.driver = None
            if raise_on_error:
                raise ConnectionError(f"Neo4j query failed: {e}") from e
            return []
