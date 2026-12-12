from . import agy, claude

ADAPTERS = {"claude": claude, "agy": agy}


def get(provider: str):
    return ADAPTERS[provider]
