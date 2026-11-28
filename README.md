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

Planned: F2 / F3 / F1 Academy (FIA timing PDFs), WEC / IMSA / ELMS / Asian Le Mans
(results), IndyCar, Formula E.

¹ MotoGP grid is built from Q2 (1–12) and Q1 (13 onwards); grid penalties are not applied.

## Layout

```
index.json                                   series, capabilities, available seasons
{series}/{season}/calendar.json              finished events and their sessions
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

Data comes from Jolpica-F1, motogp.com and NASCAR, and remains theirs. This is an
independent, non-commercial project, not affiliated with or endorsed by any series,
governing body or team.
