---
name: thinkdraw
description: Draw an editable 2D chemical structure from a complete InChI or a standard English chemical name. Use for offline chemical drawings that need shared SVG, PNG, MOL and ACS Document 1996 CDXML output.
---

# ThinkDraw

Write a UTF-8 JSON request with `mode: "daily"`, an `inchi` and/or a `name`, and an optional `formula`. Supply each piece of evidence the user provided. The engine prioritizes complete InChI, checks any accompanying name and formula, and records a name fallback when it can establish the structure with local OPSIN.

Use the package entry below with absolute paths to the request and a new output directory.

```powershell
& '<skill directory>\run.ps1' '<request.json>' '<new output directory>'
```

For repository development, call `run.py` with the verified project's `thinkdraw` interpreter using `-I -B`. The source checkout requires that development environment. The package entry requires the bundled runtime and locally licensed Arial Regular.

On `success`, return the four files under `final/` and the identity record in `result.json`. `baseline/` holds the corresponding initial layout. On `needs_review`, report the identity discrepancy and request the evidence needed to resolve it. On `generation_failed` or `environment_error`, surface the reported cause. The output directory is published after all formats pass offline checks.

For blind drawing, accept the authorized `sample_id` and `inchi` in `autonomous` mode. In `fixed_layout` mode, also pass the authorized `layout` with its atom mapping and export conditions. Use only the supplied inputs. ChemDraw may optionally check native CDXML editability and operates only on a temporary copy. Use the local engine for all drawing.
