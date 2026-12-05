"""Groq list prices, USD per 1M tokens (input, output). Source: console.groq.com/docs/models and
console.groq.com/docs/model/openai/gpt-oss-20b | gpt-oss-120b, read 2026-12-06. Cached input (0.09 / 0.17) is
not used: CortexMem prompts are not cache-aligned, so costs here assume full input price. Re-check before use."""
PRICES = {"openai/gpt-oss-20b": (0.17, 0.36), "openai/gpt-oss-120b": (0.33, 0.71)}
SOURCE = "console.groq.com/docs/models (read 2026-12-06)"
