# Concept-extraction model comparison

Run: 2026-09-30 22:42  |  runs per model: 3  |  input: built-in PF101 sample

| Model | Valid JSON | Latency (s) | Tokens in/out | Concepts | Junk % | Dangling prereq % | Dupes+loops | Described % |
|---|---|---|---|---|---|---|---|---|
| gemini-3.5-flash-lite | 3/3 | 6.6 | 2293 / 1163 | 11.0 | 0 | 0 | 0.0 | 100 |
| gemini-2.5-flash-lite | 0/3 | 0.0 | 0 / 0 | 0.0 | 0 | 0 | 0.0 | 0 |
| gemini-2.5-flash | 2/3 | 33.8 | 2293 / 3903 | 37.0 | 0 | 0 | 0.0 | 100 |

Lower is better for: latency, junk %, dangling prereq %, dupes+loops. Higher is better for: valid JSON, described %.

**gemini-2.5-flash-lite errors:** NotFoundError: Error code: 404 - [{'error': {'code': 404, 'message': 'This model models/gemini-2.5-flash-lite is no longer available to new users. Please update your code to u; NotFoundError: Error code: 404 - [{'error': {'code': 404, 'message': 'This model models/gemini-2.5-flash-lite is no longer available to new users. Please update your code to u; NotFoundError: Error code: 404 - [{'error': {'code': 404, 'message': 'This model models/gemini-2.5-flash-lite is no longer available to new users. Please update your code to u

**gemini-2.5-flash errors:** invalid JSON: Expecting value: line 271 column 27 (char 14325)
