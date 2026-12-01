# Example vault

`vault/` is a small, invented fleet (two drones, a few parts, one repair ticket, two Betaflight
dumps). Nothing in it describes real hardware or a real person. Use it to try the app, or as a
template for your own vault:

```bash
cp -r examples/vault ~/fleet-vault
cd ~/fleet-vault && git init -q && git add -A && git commit -q -m "start from the example vault"
FLEET_VAULT=~/fleet-vault python -m app      # http://127.0.0.1:8787
```

The vault should be a git repository: the app commits every change it makes, and refuses to touch
a file that has uncommitted edits. Without git it still works, but nothing is committed.

The file formats are described in the main README ("Vault layout").
