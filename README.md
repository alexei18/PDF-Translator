# PDF Translator

Translates a PDF and leaves the page as it was. Tables, columns, formulas, stamps, pictures, links and form fields stay where they are; only the words change.

## How it works

The PDF is not converted to HTML and rebuilt. It is edited in place:

1. **Read.** The page's drawing instructions are interpreted glyph by glyph, then grouped into paragraphs, cells, bullets and labels. Formulas become fixed pieces that travel with the sentence.
2. **Translate.** Only text goes to the model, with light tags for bold, links and formulas. It first gets a short brief about the document (domain, register, terminology), so terms stay consistent across pages.
3. **Check.** Numbers, formulas and formatting are compared with the original. A segment that fails is translated again; what still looks doubtful is shown to the reader.
4. **Set.** The original letters are removed from the file and the translation is typeset in their place, in the same font when it has the needed letters, otherwise in the closest match. Text that does not fit is first shortened by the model, then condensed or reduced.

Scanned pages go through Tesseract. The recognised words are cleaned off the image and set again at the same angle. Labels inside diagrams are handled the same way; photographs are left alone.

## Run it

You need Python 3.13, Node 22 and, for scans, Tesseract with the languages you use.

```bash
pip install -r requirements.txt
```

```bash
npm --prefix web ci && npm --prefix web run build
```

```bash
cp .env.example .env
```

Put a `GEMINI_API_KEY` in `.env` ([get one here](https://aistudio.google.com/apikey)), then:

```bash
python -m app
```

Open http://localhost:8000.

### Docker

```bash
docker build -t pdf-translator .
```

```bash
docker run --env-file .env -p 8000:8000 -v pdf-data:/data pdf-translator
```

Railway finds the `Dockerfile` by itself and sets `PORT`; add `GEMINI_API_KEY` to the service variables. Mount a volume at `/data` to keep the translation memory between deploys.

## Settings

| Variable | Default | |
|---|---|---|
| `GEMINI_API_KEY` | | Gemini API key |
| `LLM_BASE_URL`, `LLM_API_KEY` | | any other OpenAI-compatible service |
| `GEMINI_MODEL` | `gemini-3.1-flash-lite` | model for Standard |
| `GEMINI_MODEL_PRECISE` | `gemini-3.8-flash` | model for Precise, which also reviews its own translation |
| `GEMINI_MODEL_FALLBACK` | `gemini-3.5-flash-lite` | used when the first one is overloaded |
| `LLM_CONCURRENCY` | `6` | parallel requests per job |
| `WORKERS` | `2` | jobs at the same time |
| `KEEP_HOURS` | `24` | files and results are deleted after this |
| `MAX_FILE_MB`, `MAX_PAGES` | `100`, `500` | upload limits |
| `JOBS_PER_HOUR` | `0` | limit per address, 0 for none |
| `DATA_DIR` | `./data` | uploads, results, translation memory, downloaded fonts |
| `HOST`, `PORT` | `127.0.0.1`, `8000` | |

There are no user accounts. Anyone who can open the site can spend your API quota, so set `JOBS_PER_HOUR` or put the site behind a login before making it public.

## Code

```
app/main.py            HTTP API, serves the front end
app/jobs.py            queue, progress events, clean-up; every job is a child process
app/worker.py          one job: read, translate, set, report
app/engine/interp.py   content stream interpreter and glyph removal
app/engine/layout.py   glyphs to paragraphs, cells, labels, formulas
app/engine/typeset.py  line breaking, fitting, drawing
app/engine/fonts.py    font matching, shaping, subsetting
app/engine/ocr.py      scanned pages and text inside figures
app/engine/translate.py  prompts, checks, repair, translation memory
web/                   React front end (EN, RO, RU)
```

Development: `python -m app` in one terminal, `npm --prefix web run dev` in another.

```bash
pip install -r requirements-dev.txt && python -m pytest
```

The tests draw their own PDFs and use a local stand-in for the model, so they need no key and cost nothing.

## Known limits

- Reading order in right-to-left languages is correct inside each block, but tables and columns are not mirrored.
- Handwriting is not recognised.
- Translated pages of tagged (accessible) PDFs lose the link between the tags and the new text.
- Signed PDFs lose their signature validity, as with any edit.

## License & Copyright

© 2026 Onea Alexei. All rights reserved.

This repository is public for viewing purposes only. You are **NOT** allowed to use, copy, modify, distribute, or claim ownership of this code.

The bundled fonts in `assets/fonts` belong to their authors and are distributed under the SIL Open Font License or the Apache License.

## Demo on Vercel (branch `vercel`)

Vercel cannot run the translation server (Tesseract, long child processes, files
on disk), so this branch builds the interface alone, with `VITE_DEMO=1`. It
replays three real translations stored in `web/public/demo`; nothing is uploaded
or translated. `vercel.json` holds all build settings. In the Vercel project set
the production branch to `vercel`. Without `VITE_DEMO` the front end works
with the server as on `main`.

Locally: `VITE_DEMO=1 npm run dev --prefix web`.
