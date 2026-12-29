# Third-party notices

## BAX

- Project: `JohnJinHM/BAX` — https://github.com/JohnJinHM/BAX
- Used for: replay Format v1 protocol cross-checking, semantic payload structure, scene coordinate conventions, and cached replay-map metadata/minimap/height assets.
- Code license: MIT; see `licenses/BAX-LICENSE.txt`.
- BAX notice: Copyright (c) 2026 BAX contributors.
- Map images and extracted game data remain Broken Arrow game assets; their presence in the local `assets/` cache does not relicense them as MIT.

## ba-sandbox（断箭沙盘）

- Project: `exusiaiwei/ba-sandbox` — https://github.com/exusiaiwei/ba-sandbox
- Used for: cached unit/spec static dictionary (`public/units.json`) and as a reference for later high-resolution terrain/LOS work.
- License and asset attribution: see `licenses/ba-sandbox-LICENSE.txt` and the upstream `CREDITS.md`.
- Unit names, parameters, and other extracted game data retain their original rights.

The local `assets/` directory is ignored by Git. Users can regenerate the required cache with `python3 -m ba_analyzer assets <scene>`. No third-party project is represented as the author of BA Analyzer.
