# Atmos stock photos

Photos behind the menu groups, the tablet start screen and Bar Story.
The file names are fixed: `MenuCategory.photo_static_path` and the templates
point at exactly these eight files, and production serves static files
through a manifest, so a missing file fails the page. Replace a photo by
overwriting its file, never by renaming it.

| File | Used for | Size |
|---|---|---|
| `hero-bar.jpg` | Tablet start screen background | 1600×1000 |
| `story.jpg` | Bar Story header | 1600×1000 |
| `cat-cocktails.jpg` | Menu group: cocktails | 1200×500 |
| `cat-beer-wine.jpg` | Menu group: beer and wine | 1200×500 |
| `cat-soft.jpg` | Menu group: soft drinks, alcohol-free | 1200×500 |
| `cat-coffee.jpg` | Menu group: coffee and tea | 1200×500 |
| `cat-snacks.jpg` | Menu group: snacks and food | 1200×500 |
| `cat-bar.jpg` | Menu group: anything else | 1200×500 |

Keep each file under about 200 KB. Only use photos whose licence allows
commercial use without attribution, with no recognisable faces and no brand
logos, and list each one in `CREDITS.md`.

## Menu item photos

`items/` holds square photos of common drinks and bar snacks (480×480 WebP).
`MenuItem.stock_photo_path` picks one by whole words in the item's name
(for example "negroni", "pils", "rosé", "olives") and the menu and cart show
it when staff have not uploaded a photo of their own. An item whose name
matches nothing shows no photo. To add a photo, add the file here and a line
to `MenuItem._STOCK_PHOTO_WORDS`; the test checks every listed file exists.
