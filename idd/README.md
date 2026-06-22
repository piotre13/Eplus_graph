# Drop Energy+.idd files here for precise edge detection

The tool reads an IDF's `Version` and looks here for a matching schema.

Name the file with the version so it can be matched, e.g.:

- `9.4.idd`
- `V9-4-0-Energy+.idd`
- `Energy+_22.1.idd`

You can copy these from an EnergyPlus install (`Energy+.idd` in the install
root). With a matching IDD present, edges are detected from the schema
(`\object-list` / `\reference`) instead of by name-matching — fewer false
positives and edges become typed.

If nothing here matches, the tool falls back to the heuristic (works on any
version). You can also point at one file directly:

```bash
EPLUS_IDD=/path/to/Energy+.idd python -m idfgraph
# or
python -m idfgraph --idd /path/to/Energy+.idd
```
