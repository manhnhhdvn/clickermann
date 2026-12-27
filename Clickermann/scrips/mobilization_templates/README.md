# Mobilization glyph reference crops

These 12 PNGs are small crops from the personal exclusive selection screenshots
captured on 2026-12-19 JST. The original 432×768 images and all
account UI outside each icon crop are excluded from the repo. Each rectangle is
72×54 px, starting at `(center_x - 36, card_top_y + 20)` in the original image.

| Family | Source screenshot | Center x | Card top y |
| --- | --- | ---: | ---: |
| topup | IMG_2924.webp | 91 | 159 |
| gems | IMG_2924.webp | 342 | 159 |
| forgehammer | IMG_2924.webp | 91 | 318 |
| truegold | IMG_2924.webp | 342 | 318 |
| hero_shard | IMG_2924.webp | 91 | 476 |
| speedup | IMG_2924.webp | 342 | 476 |
| governor_charm | IMG_2925.webp | 91 | 161 |
| training_power | IMG_2925.webp | 216 | 161 |
| governor_gear | IMG_2925.webp | 342 | 161 |
| beast | IMG_2926.webp | 91 | 491 |
| terror | IMG_2926.webp | 216 | 491 |
| gathering | IMG_2927.webp | 216 | 308 |

Test crops in `../tests/fixtures/mobilization` identify their source frame in the
filename. Seventeen positive crops use a different frame from their respective
seed; ten families have that independent evidence, including seven crops in the
held-out 576×1024 `IMG_3021.webp` frame. Beast and Terror currently have seed-only
evidence. Three negative crops show non-glyph areas. Resizing a crop is an extra
scale test, not a new independent frame.

These personal glyphs cannot establish shared-board layout, availability,
refresh readiness, or a specific objective amount. Shared-board samples are
pending when the event opens.
