# Geist fonts (vendored)

- Package: `geist` 1.10.0 (npm, a dev dependency of `server/tailwind`), files
  `dist/fonts/geist-sans/Geist-Variable.woff2` and `dist/fonts/geist-mono/GeistMono-Variable.woff2`
- SHA-256: `Geist-Variable.woff2` `67bf41ef6cef0fc7d3e1e5abe1e04e1e1d4ba0792ae2da13658b72c1b6b7c2ef`; `GeistMono-Variable.woff2` `a3046bc79f8898944237f1a313717eb814d269de934e00f8ab9501d473f84c6e`
- Licence: SIL Open Font License 1.1 (`LICENSE.txt`, copied from the package)

The typeface of the pages (Module 3.17). Kept as local files: the restaurant network may be
offline, and the server's Content-Security-Policy allows nothing from other sites. To update:
`npm install` in `server/tailwind`, copy the two files, update this note.
