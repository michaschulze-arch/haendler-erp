"""Zahlungsbausteine für den eigenen Shop. Wie bei den Marktplätzen: eine Datei je Anbieter,
wird automatisch gefunden. Neuer Anbieter (z. B. Mollie, Klarna direkt) = neue Datei nach dem
Muster von vorkasse.py / paypal.py und ein Eintrag unter `payments:` beim Shop in config.yaml."""
import importlib
import pkgutil

from .base import PaymentProvider, PaymentResult

PROVIDERS: dict[str, type[PaymentProvider]] = {}

for _mod in pkgutil.iter_modules(__path__):
    if _mod.name.startswith("_") or _mod.name == "base":
        continue
    module = importlib.import_module(f"{__name__}.{_mod.name}")
    for obj in vars(module).values():
        if isinstance(obj, type) and issubclass(obj, PaymentProvider) and obj is not PaymentProvider and obj.key:
            PROVIDERS[obj.key] = obj


def get_provider(key: str, settings: dict) -> PaymentProvider:
    return PROVIDERS[key](settings)
