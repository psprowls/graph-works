# loadouts-io

Loadouts: a folder of agent launch profiles, read into a listing.

Band 1 of the graph-works layering. It depends on the standard library and `ruamel.yaml` only, imports no workspace sibling, and never resolves a workspace: the loadouts directory is an argument.

`<name>.md` is the shared layer and `<name>.local.md` the local layer. A local file replaces the shared loadout of the same name as a whole file. Loading never raises for a content reason: every problem is a finding with a severity, a message and the file, and a loadout with errors still appears in the listing.

```python
from pathlib import Path

from loadouts_io import load_loadouts

listing = load_loadouts(Path("loadouts"))
for loadout in listing.loadouts:
    print(loadout.name, loadout.layer, loadout.agent, loadout.findings)
```
