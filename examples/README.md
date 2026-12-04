# Example files

Everything in this folder is synthetic. `route_planner/synthetic.py` generates it, and `python3 -m route_planner demo-files <folder>` writes the same bytes again into a new or empty folder (with `--force` it overwrites files of the same names). The routes run round a made-up point in the open Atlantic Ocean, near 0.2 N 0.3 E, hundreds of kilometers from any land, so they describe no real trail or road. The rides are invented.

| File | What it is |
| --- | --- |
| `example-loop.gpx` | The planned loop, 18.6 mi. Elevations carry +/- 1 m of noise. Way tags sit on track points as `<extensions><waytags>...</waytags></extensions>`. One stretch is rougher than the default limits (`mtb:scale=2`, `smoothness=very_bad`), and one stretch has no tags. |
| `example-loop-routed.geojson` | The same loop as a router might return it. It is in the shape of a BRouter GeoJSON export, with a `messages` table of way tags per stretch, and it goes round the rough stretch on a detour. Only the position, elevation, distance and way-tag columns carry data; the cost, time and energy columns are zero. |
| `example-out-and-back.gpx` | An out-and-back, 12.3 mi, with no stretch above the default limits. |
| `reference-rides.csv` | 12 invented rides, Ride 1 to Ride 12, with round distances and climbing, and times drawn from `minutes = 5.0 x miles + 2.5 x (feet / 100)` with up to 6% noise. |
| `output.txt` | The real output of nine commands run on these files, the last a `find --dry-run` that sends nothing. `tests/test_cli.py` runs them again and checks that nothing has changed. |

## Way tags in GPX

GPX has no standard field for OpenStreetMap way tags. This tool reads one `waytags` element inside a track point's `extensions`, written as space-separated `key=value` pairs. The tags apply from that point on, until the next point that has a `waytags` element. An empty element means "no tags from here".

```xml
<trkpt lat="0.199205" lon="0.300000"><ele>400.7</ele><extensions><waytags>highway=residential surface=asphalt</waytags></extensions></trkpt>
```
