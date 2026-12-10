# Golden set for LLM extractors

Run the golden set before you change a model, a prompt or the evidence validator:

```
.venv/Scripts/python -m stockintel.cli extract eval --golden tests/golden            # needs the local LLM
.venv/Scripts/python -m pytest tests/extract/test_eval.py                           # offline (mocked LLM)
```

## Case format (one YAML file per document and module, under `tests/golden/cases/`)

```yaml
case: gabriel_fy26_audit          # unique name
module: audit                     # extractor name (stockintel extract list)
document:
  pages_file: tests/fixtures/documents/gabriel_fy26_auditor_pages.json
  #   JSON {"pages": {"203": "page text", ...}} (sparse, real page numbers)
  #   or {"pages": ["page 1 text", "page 2 text", ...]}
  # or inline:  pages: ["page 1 text", ...]
  company: Gabriel India Limited
  doc_type: annual_report
  sections:                       # optional; without sections the extractor reads the whole text
    - {section_type: auditor_report_standalone, page_from: 203, page_to: 207}
expected:
  - key: opinion                  # fact key of the module
    value: {opinion_type: unmodified, basis: standalone}   # subset of the fact value
    page: 203                     # page of the evidence (for page accuracy)
    quote: "In our opinion ..."   # optional: the predicted quote must overlap (fuzzy >= 80)
```

Value matching: numbers/booleans must be equal; strings match after normalisation when equal,
when the expected text is contained in the predicted text, or (longer texts) fuzzy >= 85.

## Metrics

| metric | meaning |
|---|---|
| precision | matched predictions / validated predictions |
| recall | matched expected facts / expected facts |
| quote-match rate | validated predictions / all predictions (quote found in the text) |
| page accuracy | matched facts whose evidence page equals the expected page |

Totals are micro-averaged over all cases (`extract.eval.summarize`).

## Adding cases

Target: 15-20 companies from different sectors (banks, NBFCs, manufacturing, IT, pharma).
Save only the pages that the labels need (small JSON, no full PDFs, < 300 KB) under
`tests/fixtures/documents/`, label the facts by hand, and check each quote against the page.
