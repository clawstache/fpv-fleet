#!/usr/bin/env bash
# Stub for the optional host snapshot tool (FLEET_TOOL): echoes fixture-shaped output. Never touches hardware.
if [ "$1" != snapshot ]; then echo "stub: unsupported $*"; exit 2; fi
echo "demo-5in (Kestrel) saved /tmp/vault/configs/demo-5in/2026-01-12_120000.txt"
echo "3 line(s) changed"
echo "- set failsafe_procedure = DROP"
echo "+ set failsafe_procedure = GPS-RESCUE"
echo "+ aux 3 13 3 1700 2100 0 0"
exit 0
