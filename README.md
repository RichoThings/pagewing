<p align="center">
  <img src="docs/logo.png" width="112" alt="Pagewing logo">
</p>

<h1 align="center">Pagewing</h1>

<p align="center">A fast PDF viewer for Windows that uses very little memory.</p>

Pagewing stays around 150 MB of RAM while scrolling through a 1,279-page scanned textbook.
It is a single Python file built on [MuPDF](https://mupdf.com/) (through
[PyMuPDF](https://github.com/pymupdf/PyMuPDF)) and Tk, with no browser engine inside.

## Download

Get the latest version from the
[Releases page](https://github.com/RichoThings/pagewing/releases/latest). Neither download
needs Python, and both are for 64-bit Windows 10 and 11.

- **Pagewing-Setup-x.y.z.exe** installs Pagewing for your Windows account (no admin rights)
  and can add it to the **Open with** menu for PDF files.
- **Pagewing-x.y.z-portable.zip** needs no installation: unzip it anywhere and run
  `Pagewing.exe`.

Pagewing isn't code-signed yet, so the first time you run it Windows SmartScreen may say
"Windows protected your PC". Click **More info**, then **Run anyway**. Each release lists
SHA-256 checksums so you can check your download.

## Features

**Reading**

- Continuous, smooth scrolling; zoom at the mouse pointer (Ctrl + wheel), fit width, fit page, rotate
- Page thumbnails and the document's outline in a sidebar; go to page
- Recent files that reopen at the page you left
- Search with every match highlighted; select and copy text; clickable links with Back
- Focus mode (F11) that hides everything except the page
- Password-protected PDFs, document properties, printing
- A live RAM meter in the status bar

**Reading modes**: Light, Sepia, Eye care (soft green), Dark, Dark app (dark window, original
page colours) and Night (amber text, very little blue light). In Dark and Night, highlights can
keep their real colours.

**Annotations**: the annotation panel has

- a highlighter, underline and strikethrough that stay switched on, so any text you select gets marked
- a pen in three widths, and an eraser for highlights, lines and drawings
- six colours for each tool plus a custom colour picker (your choices are remembered)
- undo and redo (Ctrl+Z / Ctrl+Y)

They are saved as standard PDF annotations, so other PDF apps show them too.

**Text recognition (OCR)**: scanned pages can be made selectable and searchable with the OCR
engine built into Windows 10 and 11. Nothing extra to download, and nothing leaves your PC.
Save the PDF to keep the recognised text in it.

## Run from source

You need Windows 10 or 11 and Python 3 (developed on Python 3.11). Download or clone this
repository, then in its folder run:

```
pip install -r requirements.txt
python pagewing.py
```

Only `pymupdf` is strictly required. The other packages are optional: `psutil` (RAM meter),
`pillow` (Dark and Night colours, app icon) and the `winrt-*` packages (OCR).

### Make it a normal Windows app (optional)

```
python register_windows.py
```

This builds `Pagewing.exe` with the C# compiler that ships with Windows and adds Pagewing to
the **Open with** menu for PDF files. It only touches your own Windows account (no admin
rights) and does not change your default PDF app. To make Pagewing the default, right-click a
PDF > Open with > Choose another app > Pagewing > Always.

`Pagewing.exe` runs Python inside its own process, so Task Manager and the taskbar show
"Pagewing" with its own icon. It uses the Python installation it was built with, so run the
script again after moving the folder or upgrading Python. To undo everything:
`python register_windows.py --remove`.

`Pagewing.bat` is a simpler launcher: double-click it, or drop a PDF on it.

## Keyboard shortcuts

| Keys | Action |
|---|---|
| Ctrl+O, Ctrl+S, Ctrl+Shift+S | Open, save, save as |
| Ctrl+P, Ctrl+N | Print, new window |
| Ctrl+W, Ctrl+Q | Close the document, quit |
| Ctrl+F, F3, Shift+F3 | Search, next match, previous match |
| Ctrl+G | Go to page |
| Ctrl+Plus, Ctrl+Minus, Ctrl+wheel | Zoom in, zoom out |
| Ctrl+0, Ctrl+9, Ctrl+1 | Fit width, fit page, 100 % |
| R | Rotate |
| D, Shift+D | Next, previous reading mode |
| F4 | Show or hide the sidebar |
| F11 | Focus mode |
| Alt+Left | Back (after following a link) |
| Ctrl+C, Ctrl+A | Copy, select all |
| Ctrl+H | Highlight the selected text |
| V, H, U, S, P, E | Select, highlighter, underline, strikethrough, pen, eraser |
| Ctrl+Z, Ctrl+Y | Undo, redo |
| Ctrl+R | Recognise text (OCR) |
| Space, Shift+Space, Page Up, Page Down | Scroll by a screen |
| Home, End | First page, last page |

## How it stays light

- Only what is on screen is drawn, in 1024-pixel tiles, so even 800 % zoom never needs a
  giant page image.
- Drawn tiles live in a 24 MB cache and thumbnails in a 6 MB cache. MuPDF's drawing lists are
  kept for the last 4 pages only.
- MuPDF's own cache is trimmed after every redraw and emptied every 24 new pages.
- OCR runs in a separate short-lived process, so its memory goes back to Windows as soon as it
  finishes.
- The window is plain Tk: no browser engine, no Qt.

## Privacy

Pagewing has no accounts, telemetry or update checks, and makes no network connections of its
own (links you click open in your browser). It remembers recent files, the last page of each
and your settings in `%APPDATA%\Pagewing\state.json`.

## Known limitations

- Made for Windows 10 and 11. OCR, the `.exe` and the Open with entry are Windows-only.
- Printing goes through Windows' print command for PDF files, so it depends on your default
  PDF app.

## Project files

| File | What it is |
|---|---|
| `pagewing.py` | The whole app |
| `register_windows.py` | Builds `Pagewing.exe` and adds Pagewing to Open with |
| `Pagewing.bat` | Simple launcher without the `.exe` |
| `requirements.txt` | Python packages |
| `packaging/build.py` | Builds the release: standalone app, portable zip and installer |
| `packaging/pagewing.iss` | Installer script ([Inno Setup](https://jrsoftware.org/isinfo.php) 6) |
| `docs/logo.png` | The logo (the app draws it from code) |

To build a release yourself: `pip install -r requirements.txt pyinstaller`, install Inno
Setup 6, then run `python packaging/build.py`. The results land in `dist/`.

## License

Pagewing is free software under the GNU Affero General Public License v3.0 (see `LICENSE`).
It uses that licence because MuPDF and PyMuPDF are AGPL-licensed (Artifex also sells
commercial licences for them).

Built with [MuPDF](https://mupdf.com/) and [PyMuPDF](https://github.com/pymupdf/PyMuPDF)
by Artifex, [Pillow](https://python-pillow.org/), [psutil](https://github.com/giampaolo/psutil)
and [PyWinRT](https://github.com/pywinrt/pywinrt). Icons come from the Segoe Fluent Icons and
Segoe MDL2 Assets fonts that ship with Windows (not included here).
