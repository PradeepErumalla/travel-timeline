# Travel Timeline Image Collage

A Windows desktop application for creating chronological image and PDF collages.

The app imports images and PDF pages, automatically orders them by EXIF date,
PDF metadata date, or file modification time, and exports a customizable collage
as an optimized PDF.

## Features

- Import common image formats, HEIC images, and PDFs
- Sort images chronologically by date and time
- Random or fixed 2x4 collage layouts
- Per-image zoom, pan, crop, rotation, flip, and color adjustments
- Custom page size, orientation, margins, gaps, borders, and JPEG quality
- Export to PDF at up to 300 DPI

## Setup

```powershell
python -m pip install -r requirements.txt
python image_pdf_collage.py
```

## Build an executable

```powershell
python -m pip install pyinstaller
pyinstaller --noconsole --onefile --name ImagePDFCollage image_pdf_collage.py
```
