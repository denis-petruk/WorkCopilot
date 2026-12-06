"""LLM infrastructure package.

Import the concrete gateway or adapter from its module; the package initializer
intentionally imports neither so gateway-only callers do not pull in a provider.
"""
