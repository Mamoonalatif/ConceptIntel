# Concept-extraction model comparison

Run: 2026-09-30 23:03  |  runs per model: 3  |  input: built-in PF101 sample

| Model | Valid JSON | Latency (s) | Tokens in/out | Concepts | Junk % | Dangling prereq % | Dupes+loops | Described % | Est. cost / call (USD) |
|---|---|---|---|---|---|---|---|---|---|
| gemini-3.5-flash-lite | 3/3 | 5.0 | 2293 / 1079 | 10.3 | 0 | 0 | 0.0 | 100 | 0.00000 |
| qwen/qwen3.8-27b:free | 0/3 | 0.0 | 0 / 0 | 0.0 | 0 | 0 | 0.0 | 0 | 0.00000 |
| google/gemma-4-26b-a4b-it:free | 0/3 | 0.0 | 0 / 0 | 0.0 | 0 | 0 | 0.0 | 0 | 0.00000 |
| nvidia/nemotron-3-super-120b-a12b:free | 1/3 | 58.8 | 2317 / 6470 | 24.0 | 0 | 0 | 0.0 | 100 | 0.00000 |
| liquid/lfm-2.5-2.6b:free | 3/3 | 59.7 | 2324 / 2659 | 5.0 | 0 | 0 | 0.0 | 100 | 0.00000 |

Lower is better for: latency, junk %, dangling prereq %, dupes+loops. Higher is better for: valid JSON, described %.

**qwen/qwen3.8-27b:free errors:** empty content (finish_reason=length); empty content (finish_reason=length); RateLimitError: Error code: 429 - {'error': {'message': 'Provider returned error', 'code': 429, 'metadata': {'raw': 'qwen/qwen3.8-27b:free is temporarily rate-limited upstream.

**google/gemma-4-26b-a4b-it:free errors:** RateLimitError: Error code: 429 - {'error': {'message': 'Provider returned error', 'code': 429, 'metadata': {'raw': 'google/gemma-4-26b-a4b-it:free is temporarily rate-limited ; RateLimitError: Error code: 429 - {'error': {'message': 'Provider returned error', 'code': 429, 'metadata': {'raw': 'google/gemma-4-26b-a4b-it:free is temporarily rate-limited ; RateLimitError: Error code: 429 - {'error': {'message': 'Provider returned error', 'code': 429, 'metadata': {'raw': 'google/gemma-4-26b-a4b-it:free is temporarily rate-limited 

**nvidia/nemotron-3-super-120b-a12b:free errors:** invalid JSON: Expecting property name enclosed in double quotes: line 2 column 1 (char 2); invalid JSON: Expecting value: line 1 column 1 (char 0)
