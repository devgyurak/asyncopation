# Asyncopation logo

![Asyncopation](png/asyncopation-horizontal-color.png)

**Idea:** an A in three beats; the crossbar comes in late. That is syncopation, the off-beat in the name. The green marks
the late beat and nothing else.

![The logo on a README, a website, a browser tab, an app icon, a sticker and a shirt](png/mockups.png)

[presentation.html](presentation.html) is the same as slides (download it and open it in a browser).

## Which file

| Use | File |
|---|---|
| README, website header, slides | `logo/asyncopation-horizontal-color.svg`, on dark `-on-dark.svg` |
| Narrow or square space, 160 px and wider | `logo/asyncopation-stacked-color.svg`, on dark `-on-dark.svg` |
| The name is already next to it | `logo/asyncopation-symbol-color.svg`, on dark `-on-dark.svg` |
| Symbol at 24 px or less | `logo/asyncopation-symbol-small-color.svg`, on dark `-on-dark.svg` |
| Name only | `logo/asyncopation-wordmark-color.svg`, `-black.svg` or `-white.svg` |
| One colour (print, engraving, embroidery) | the `-black.svg` or `-white.svg` version |
| Browser tab, app icon, avatar | `icons/` |
| A tool that takes no SVG | `png/` (transparent) |

The SVG files are the masters: outlines only, no font needed. `-on-dark` and `-white` are drawn slightly thinner, because
light shapes on a dark ground look heavier, so do not recolour the other versions to get them.

## Clear space and size

Keep a margin of twice the height of the crossbar on every side. It scales with the logo.

| Version | Smallest on screen | Smallest in print |
|---|---|---|
| Horizontal | 120 px wide | 30 mm wide |
| Stacked | 96 px wide | 25 mm wide |
| Symbol | 24 px (`-small` from 16 px) | 6 mm |

## Colour

| Name | HEX | RGB | CMYK | Pantone | Use |
|---|---|---|---|---|---|
| Ink | `#17171F` | 23 23 31 | 26 26 0 88 | Black 6 C | the logo on light, tiles |
| Off-beat Green | `#12855A` | 18 133 90 | 86 0 32 48 | 7725 C | the crossbar on light, small accents |
| Off-beat Green, light | `#44B78B` | 68 183 139 | 63 0 24 28 | 7723 C | the crossbar on dark and on tiles |
| White | `#FFFFFF` | 255 255 255 | 0 0 0 0 | - | the logo on dark |

The CMYK values are calculated and the Pantone colours are the nearest guess: check both against a proof before printing.
The contrast is 4.6:1 for the green on white and 7.1:1 for the light green on Ink. Do not swap them: the light green is too
pale on white, the other one too dark on Ink. Django's own dark green (`#092E20`) does not work for the crossbar, because next
to Ink it looks black.

On a photo or a pattern, use the black or the white version on a calm area, or the symbol on its tile
(`icons/app-icon.svg`).

## Do not

- put the crossbar back in the middle, or give the green to another part
- stretch, rotate, outline or shade the logo, or add a gradient
- change the size or the distance of the parts of a lockup
- type the name in a font instead of using the wordmark
- put the colour version on a dark ground: that is what `-on-dark` is for

## Icons on a website

Copy `icons/` to the root of the site:

```html
<link rel="icon" href="/favicon.ico" sizes="32x32">
<link rel="icon" href="/favicon.svg" type="image/svg+xml">
<link rel="apple-touch-icon" href="/apple-touch-icon.png">
<link rel="manifest" href="/site.webmanifest">
```
