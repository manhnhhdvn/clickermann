# Nomadic Merchant evidence templates

Prepared 2026-12-19 JST from a three-slot screenshot and supplied
exclusive shop captures IMG_3170, IMG_3171, IMG_3173 and IMG_3174, normalized to
550×978 game content. The desktop view was cropped at x=7, 866, 1725 and y=49,
width 811 height 1441 before normalization. Test fixtures retain cropped game
content with balances obscured. No emulator title, desktop or account ID is kept.

- Currency templates are cropped from price strips in the three-slot image.
- Real item templates use the icon tile, excluding most quantity/time overlays.
  VIP 10/100 and Advanced Teleporter additionally use the three inventory images
  dated 16.42.48, 16.42.53 and 16.42.56. These labels are not prices.
- The dark price numeral atlas is extracted from actual labeled 20, 400, 100,
  19, 470, 63, 500K, 8,000, 260, 53 and 375 strips at multiple thresholds;
  associated photo/scale variants improve separation without lowering acceptance
  thresholds. The 8 seed is from low-resolution IMG_3170. Light numerals use
  actual reset 100/500 and the verified white countdown timer numerals.
- Header art, selected tab, remaining labels and refresh button templates are
  crops of the user-provided merchant screenshots in English and Japanese.
- Alpha reference sprites are from individually named KingShot Toolkit item
  pages under [item data](https://ks-toolkit.com/data/items/), checked on
  2026-12-19 JST. Page identifiers are `random-teleporter`, `advanced-teleporter`,
  `alliance-teleporter`, `territory-teleporter`, `hero-xp`, `vip-points`, `vip-time`,
  `conquest-skill-books`, `expedition-skill-books`, `general-speedup-minutes`,
  `training-speedup-minutes`, `construction-speedup-minutes`,
  `research-speedup-minutes`, `healing-speedups`, `learning-speedups`, `quick-march`,
  `transfer-passes`, `protection-shield`, and `enhancement-xp`. Only trimmed glyph
  reference images with their alpha masks are retained for matching.

Reference-only glyph recognition is covered by synthetic composite tests and
needs live merchant verification. User-supplied screenshots verify the real
currency/layout/price/remaining states. Actual purchase and refresh dialogs,
more than two rows on the live game, and sold-out displays remain Windows
verification cases.

Windows evidence at 18:14 JST on 2026-12-19:

- The actual 550×978 capture ends inside the selected Nomadic Merchant tab.
  `tab_win_en` uses the visible selected background and Nomadic text from
  account 1; the merchant illustration and both strict match thresholds are
  retained. Correct raw crops from all three accounts and the separate wrong
  VIP view are replay fixtures with balances obscured.
- `left_win_en` is the first-row remaining label from that capture. The existing
  independent numeral check and confidence requirements remain in place.
- `item_hero_xp` and `item_hero_xp_photo` use the observed 1K bottle from the
  runtime crop and separately normalized desktop screenshot of account 2; the
  account 3 bottle is a separate test example. `item_research_hour` uses the
  account 2 research speedup, and `item_commodity_bread_gray` is the account 1
  gray bread tile. The extra dark 9 masks come from the visible 19 price in
  the desktop screenshot. No recognition thresholds were lowered.

Amount recognition uses the `money_digits.npz` glyphs and `balance_gem.png`
from the same three 550×978 crops. White balance digits and B/M suffixes are
from the observed gem/resource labels. Dark K/M suffixes are from 670K and 1M
prices; the opposite-polarity suffix shapes seed white K and dark B, which
remain subject to the same confidence tests. The actual resource prices
16,000, 3,750 and 8,000 are independently checked. Dark 6/8 variants use those
observed labels and the normalized desktop photo. The `money_mixed` fixture
recombines individual balance text strips from different accounts; other
committed board fixtures obscure balance values.

Windows evidence at 19:32 JST on 2026-12-19:

- `item_construction_en` uses the English five-minute construction tile's
  hammer and arrows. `item_commodity_stone_gray` uses the separate gray stone
  tile. Both retain the existing category score, separation margin and healing
  veto; no price text belongs to either icon template.
- The dark numeral 9 variants are from the 950 diamond random-teleporter price.
  White numeral variants include 9 and 8 from the physical gem balance, 9 from
  the compact resource balance, and 3 from a normalized desktop crop. Gem
  reading additionally checks masks at brightness 205 and 210 to separate
  neighboring glyphs while retaining the existing confidence and agreement
  thresholds. Resource mask thresholds are unchanged.
- The `win1932` board fixtures hide all balances. The `money1932` strips
  recombine individual white glyphs into synthetic amounts and contain no
  original complete account balance.

Windows evidence at 01:18 JST on 2026-12-20:

- `popup_buy_en`, `popup_slider` and `popup_gem` are cropped from the
  actual English Buy form for the VIP XP item priced 19 gems. The separate
  `popup_digits.npz` samples use visible price, quantity and balance glyphs
  from that form. `popup_balance_gem` is the icon next to its current balance.
  These assets are used only after a currency probe, with normal card OCR
  unchanged. The `buy_popup_19` test fixture removes the surrounding screen
  and account balance. No Japanese Buy form was supplied.

Windows evidence at 01:57 JST on 2026-12-20:

- `item_healing_en` uses the five-minute healing card observed in account 1.
  `healing_cross` isolates its green cross. Healing glyph matching also checks
  the verified arrow reference, independent of duration text and rarity.
  The new `win0157_1` test fixture obscures balances. The one-hour EN/JA forms
  are synthetic glyph tests pending a matching live screenshot.

Windows evidence at 06:28 JST on 2026-12-20:

- `item_hero_xp_5k` is the actual blue five-thousand Hero XP tile priced 110
  gems. The existing one-thousand green tile remains supported. When the
  quantity overlays the bottle neck, a separate masked-body comparison
  supplements the full alpha reference and requires a clear lead over
  other item glyphs. The `win0628_1` replay fixture obscures balances.
- The actual 06:37 inventory screenshot provides green 1K, blue 5K, purple
  10K and orange 50K examples. The 62-pixel Hero XP reference scale covers
  the slightly larger bottle glyph without changing any score threshold.
  The inventory test strip contains three new positive tiers and four
  neighboring non-XP icons, with inventory totals obscured.

Windows evidence at 06:48–06:50 JST on 2026-12-20:

- The shop photo contains a five-minute training speedup priced 63 gems.
  The full reference can miss it when the duration is drawn over the glyph.
  The reference fallback now masks the duration and inventory-total areas
  and weights the distinguishing lower-left suffix, while requiring the
  full reference family and masked result to agree. The healing cross
  still must be recognized separately.
- The 19 actual speedup inventory tiles cover general, construction,
  training, research, healing and learning in all supplied durations.
  Four VIP/teleport inventory tiles verify VIP 10/100, Advanced Teleporter
  and Territory Teleporter; teleporter fallback masks only the bottom-right
  quantity area. The inventory fixture obscures totals. The shop photo
  fixture obscures balances. No item purchase policy or OCR price rule changes.

Windows evidence at 07:18–07:23 JST on 2026-12-20:

- `item_commodity_wood_shield` is the actual 1M shielded wood tile priced
  100 gems. `commodity_glyphs.npz` stores only the central artwork from
  observed distinct bread, wood, stone, iron packs and resource chests;
  the duration/amount, count, and bottom-right shield are outside the crop.
  A strong body match is only used when the other item classifications
  have not succeeded. The resource card purchase policy is unchanged.
  The separate `win0718_3` and `commodity_inventory_variants` fixtures
  obscure balances and inventory totals respectively.

Windows evidence at 07:51 JST on 2026-12-20:

- The actual paid 50-gem refresh control sits six pixels below the earlier
  mobile examples. The price OCR and the targeted live hash now both follow
  the detected gem's vertical position. The existing glyph atlas and
  confidence thresholds remain sufficient for 50, 100 and 500. The price
  strip extends through the game edge and requires a blank 16-pixel trailing
  margin. All physical pixels of that margin have a separate live hash. Two
  `light_2` digit samples from the actual 200-gem Windows photo support that
  price without lowering confidence thresholds. The `win0751_2`,
  `photo_refresh100` and `photo_refresh200` fixtures obscure account balances.

Windows evidence at 10:37 JST on 2026-12-20:

- Added one observed white 0 glyph at brightness mask 220 to the money atlas.
  Confidence, separation and independent mask agreement are unchanged. The
  `money1037_3` test strip rearranges the original glyphs into a different
  amount and retains no complete original balance.

Windows Discord recognition evidence on 2026-12-20:

- Added one verified white 5 glyph from the received Merchant crop at brightness
  mask 200. The `money_discord_5` fixture rearranges its digits into a different
  amount. Confidence, margin and agreement requirements remain the same.
