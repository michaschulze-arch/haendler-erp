"""Schnittstellen werden automatisch gefunden: jede Datei in diesem Ordner (außer solchen,
die mit _ beginnen) mit einer Klasse, die von Connector erbt und `channel` setzt."""
import importlib
import pkgutil

from .base import CAPABILITY_LABELS, Connector

CONNECTORS: dict[str, type[Connector]] = {}

for _mod in pkgutil.iter_modules(__path__):
    if _mod.name.startswith("_") or _mod.name == "base":
        continue
    module = importlib.import_module(f"{__name__}.{_mod.name}")
    for obj in vars(module).values():
        if isinstance(obj, type) and issubclass(obj, Connector) and obj is not Connector \
                and obj.channel not in ("base", ""):
            CONNECTORS[obj.channel] = obj


def get_connector(channel: str, credentials: dict) -> Connector:
    if channel not in CONNECTORS:
        raise ValueError(f"Unbekannter Kanal: {channel}. Verfügbar: {', '.join(sorted(CONNECTORS))}")
    return CONNECTORS[channel](credentials)
