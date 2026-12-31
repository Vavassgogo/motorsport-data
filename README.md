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
| `wec`, `alms` | WEC, Asian Le Mans Series | Al Kamel classic site when it answers², a public archive of its CSVs, otherwise Wikipedia | ✓ | ² | ✓ (nearly all) | 3 per lap |
| `f2`, `f3` | FIA Formula 2, Formula 3 | Wikipedia³ results, FIA sector analysis PDFs for laps | ✓ | pole only | ✓ (2024 on) | 3 per lap |
| `indycar` | IndyCar Series | indycar.com results, INDYCAR Section Data reports | ✓ | ✓ | ✓ | ~12 sections per lap |
| `motoe` | MotoE | motogp.com results API and timing PDFs | ✓ | ✓ | ✓ (2023 on) | 4 per lap |
| `dtm` | DTM | Wikipedia results, ADAC timing sheets | ✓ | ✓ | ✓ (2023 on) | 3 per lap |
| `super-formula` | Super Formula | Wikipedia results, Suzuka Circuit lap sheets | ✓ | ✓ | Suzuka, 2024 on; others approximate | 4 per lap |
| `gtwc-europe` | GT World Challenge Europe | gt-world-challenge-europe.com | ✓ | – | approximate | – |
| `f1-academy`, `formula-e`, `supercars`, `btcc` | F1 Academy, Formula E, Supercars, BTCC | Wikipedia results; classifications listed below | ✓ | most | approximate | – |

¹ MotoGP grid is built from Q2 (1–12) and Q1 (13 onwards); grid penalties are not applied.
² WEC and Asian Le Mans moved to Al Kamel's newer app, whose back end is private and isn't used;
  their classic sites returned 503 in November 2026. The build tries them every run
  and falls back to Wikipedia results (no grid, laps or sectors) while they are down.
³ The FIA's F2/F3 timing PDFs restrict reproduction to the press, so they are not used.

Multi-class series report positions and grids within each class (`car_class`).

## Races without published lap timing

Every race has laps. Where no lap timing is public, [`msdata.replays`](src/msdata/replays)
builds them from what is, and marks the session `approximate: true`. `approx_real` lists the
parts that are real: `order` (always), `grid` (starting places), `gaps` (finishing times) and
`checkpoints` (positions published during the race). Everything else in those laps is an
estimate, race distance included where a note in the file says so.

Classifications and grids for these come from Wikipedia, TouringCars.Net, f1academy.com,
superformula.net, gt-world-challenge-europe.com, Speedsport Magazine and the ADAC. Sites
whose terms, robots.txt or bot checks rule it out are not read (TSL Timing, Speedcafe,
supercars.com, Racing Years, Motorsport-Total.com, Motorsport-Magazin.com, among others).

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
rather than estimated, except the laps of approximate replays (above). Retirements are typed as `dnf_mechanical`, `dnf_accident` or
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

Data comes from Jolpica-F1, motogp.com, NASCAR, Al Kamel Systems (WEC, ELMS and Asian Le Mans
partly through the public archive [tobi/imsa_data](https://github.com/tobi/imsa_data)), the FIA,
INDYCAR, the ADAC, Suzuka Circuit and the sites named above, and remains theirs.
Results for some series are taken from Wikipedia season articles, licensed under
[CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/); those files are
shared under the same licence. This is an
independent, non-commercial project, not affiliated with or endorsed by any series,
governing body or team.
