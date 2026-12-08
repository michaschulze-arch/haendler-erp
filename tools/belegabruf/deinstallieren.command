#!/bin/bash
# Entfernt nur den monatlichen Zeitplan. Skript, config.yaml und abgelegte Dateien bleiben.
LABEL="local.haendler-erp.belegabruf"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
rm -f "$HOME/Library/LaunchAgents/$LABEL.plist"
echo "Monatlicher Zeitplan entfernt."
read -n 1 -s -r -p "Taste drücken zum Schließen …"
