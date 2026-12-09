# tokens-io

Local LLM token counting: `count_tokens(text) -> int` over tiktoken's `o200k_base` encoding (the GPT-4o-family BPE).

Band 1 of the graph-works layering. It depends on `tiktoken` and the standard library only, and on no workspace sibling.

`o200k_base` is a deterministic, offline-cacheable proxy for Claude's true token counts. It is roughly 10-20% off Claude, but far closer than a character or byte heuristic, and unlike the Anthropic or Bedrock count-tokens API it needs no network call per count. The encoder is built once per process and cached.

The first call in a process may download the encoding if it is not already in tiktoken's cache, so a caller that must work offline should treat a failure there as "count unavailable" rather than fatal.

```python
from tokens_io import count_tokens

count_tokens("hello")  # 1
```
