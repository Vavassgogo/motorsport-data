# motorsport-data

Results and timing for several racing series, converted into one common format and
published as static JSON on GitHub Pages. It is the data layer for two iOS apps (the
race predictor and the race replay); neither app needs a server of its own.

Data: `https://vavassgogo.github.io/motorsport-data/index.json`

## Series

| Id | Series | Source | Results | Grid | Laps | Sectors |
|---|---|---|:-:|:-:|:-:|:-:|
| `f1` | Formula 1 | Jolpica-F1 | ✓ | ✓ | ✓ | – |
| `motogp`, `moto2`, `moto3` | MotoGP classes | motogp.com results API + official Analysis PDFs | ✓ | ✓¹ | ✓ | 4 per lap |
| `nascar-cup`, `nascar-oreilly`, `nascar-truck` | NASCAR national series | NASCAR results feed | ✓ | ✓ | ✓ | – |
| `imsa`, `imsa-mpc` | IMSA WeatherTech, Michelin Pilot Challenge | Al Kamel classic timing site (public CSVs) | ✓ | ✓ | ✓ | 3 per lap |
| `elms` | European Le Mans Series | Al Kamel classic timing site | ✓ | – | ✓ | 3 per lap |
| `f4-spain`, `eurocup-3` | F4 Spanish Championship, Eurocup-3 | Al Kamel classic timing site | ✓ | – | ✓ | 3 per lap |
| `wec`, `alms` | WEC, Asian Le Mans Series | Al Kamel classic site when it answers², otherwise Wikipedia | ✓ | ²| ² | ² |
| `f2`, `f3` | FIA Formula 2, Formula 3 | Wikipedia³ results, FIA sector analysis PDFs for laps | ✓ | pole only | ✓ (2024 on) | 3 per lap |
| `indycar` | IndyCar Series | indycar.com results, INDYCAR Section Data reports | ✓ | ✓ | ✓ | ~12 sections per lap |
| `motoe` | MotoE | motogp.com results API and timing PDFs | ✓ | ✓ | ✓ (2023 on) | 4 per lap |
| `f1-academy`, `formula-e`, `super-formula` | | Wikipedia | ✓ | pole only | – | – |
| `supercars`, `btcc`, `dtm`, `gtwc-europe` | Supercars, BTCC, DTM, GT World Challenge Europe | Wikipedia | ✓ | pole only | – | – |

¹ MotoGP grid is built from Q2 (1–12) and Q1 (13 onwards); grid penalties are not applied.
² WEC and Asian Le Mans moved to Al Kamel's newer app, whose back end is private and isn't used;
  their classic sites returned 503 in November 2026. The build tries them every run
  and falls back to Wikipedia results (no grid, laps or sectors) while they are down.
³ The FIA's F2/F3 timing PDFs restrict reproduction to the press, so they are not used.

Multi-class series report positions and grids within each class (`car_class`).

## Layout

```
index.json                                   series, capabilities, available seasons
{series}/{season}/calendar.json              finished events and their sessions
{series}/{season}/drivers.json               season stats per driver: results, on-track passes, lap-1 gains
{series}/{season}/standings.json             official championship points (every bonus, drop and penalty in them),
                                             from the tables in the season's Wikipedia article (CC BY-SA 4.0)
{series}/{season}/{event_id}/{session}.json  results, plus laps where the source has them
```

The format is defined in [`src/msdata/schema.py`](src/msdata/schema.py). Times are in
seconds and positions are 1-based. Anything a source doesn't publish is left out
rather than estimated. Retirements are typed as `dnf_mechanical`, `dnf_accident` or
`dnf_other`; `dnf_other` is used whenever the source doesn't give a cause.

## Known quirks of the sources

- Since 2024 Jolpica mostly reports F1 retirements as "Retired", so many fall into
  `dnf_other`. Disqualified cars show 0 laps in the result but still have lap times.
- The MotoGP results API does not say why a rider retired.
- NASCAR's lap feed sometimes holds one lap more than the official result, and a few
  races have gaps under caution. The data is published as the source gives it.

## Running it

```bash
pip install -e ".[test]"
pytest -q
python -m msdata.build --out public --series motogp --seasons 2025
```

GitHub Actions runs the build every Monday and Wednesday and publishes it to the
`gh-pages` branch. Sessions already published are skipped, so a normal run only
downloads the latest race weekend. You can also run it by hand from the Actions tab,
choosing the series and seasons.

## Credits

Data comes from Jolpica-F1, motogp.com, NASCAR, Al Kamel Systems, the FIA and INDYCAR, and remains theirs.
Results for some series are taken from Wikipedia season articles, licensed under
[CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/); those files are
shared under the same licence. This is an
independent, non-commercial project, not affiliated with or endorsed by any series,
governing body or team.
