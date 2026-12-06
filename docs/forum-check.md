# Forum check: roads riders recommend vs. discovery

A one-off check (2026-12-06): roads that motorcycle route sites and ride guides recommend within ~3 h of DFW, compared with the discovery ranking (`scripts/discover_roads.py`, test box `-98.0,32.75,-96.5,34.0`, 6,413 sections) and the drives we already have. Not repeated automatically: the regional sources are few and repeat each other, and the real forums (GL1800Riders, ADVrider) can't be read by automated tools.

**Sources read:** motorcycleroads.com (Texas top 100, North Dallas Twistys, North Texas Sweeper Heaven), rippin.app (DFW rides), Arlington Motorsports blog (Jan 2026), Riders Share, Law Tigers, Travel Oklahoma. Not readable: the GL1800Riders "twisty roads near Dallas/Ft Worth" thread (redirects to a bot paywall), Lucky Penny Cycles (404).

## Riders and discovery agree, already driven

| Road | Discovery best rank | In |
|---|---|---|
| FM 455 (North Dallas Twistys) | #32 | `stretch-fm455`, `loop-celina-weston` |
| FM 543 / FM 2862 (Weston–Anna) | #53 / #45 | `loop-celina-weston` |
| FM 121 | #67 | `loop-rr-north` |
| FM 1201 | #96 | `loop-red-river` |
| FM 373, FM 922 | #138, #166 | `loop-cross-timbers`, `stretch-cr343` |
| FM 4 (Palo Pinto–Santo), FM 205 / FM 51 (Glen Rose), Talimena, Arbuckles | outside the test box | `loop-palo-pinto`, `loop-glenrose-short`, `loop-paluxy`, `loop-talimena`, `loop-arbuckles` |

## Agree, not driven yet

- **FM 697** east of Sherman: #15 (5.7 mi, 116 deg/mi). Listed as "North Dallas, 455 onto 697" and "Highway 697". Built as `loop-fm697`.
- **FM 428** Denton–Aubrey: #66, but the curvy part is only 1.4 mi just east of Aubrey; the rest is straight. Not worth a drive on its own.

## Recommended, outside the test box (not scored)

- **FM 5 through Annetta** (Aledo to Willow Park, ~12 mi): called the best curves close to Fort Worth. Built as `stretch-fm5`.
- **Possum Kingdom west side** (TX 16, FM 2353): motorcycleroads Texas #8. Built as `loop-pk-west`, following the riders' route: FM 4 south to Santo, TX 108 to Strawn, TX 16 north through Metcalf Gap and Brad, FM 2353 past the dam overlook.

## Riders like it, discovery doesn't

- **TX 91 over Denison Dam**: #536; liked for the views. `loop-texoma` already uses it.
- **FM 730 / TX 101** (Bridgeport, LBJ Grasslands): 0.40 / 0.00; "a mix of straights and curves". The Bridgeport loop was dropped in the audit.
- **FM 677 / 373 / 922** (Forestburg–Saint Jo–Muenster): 0.4–0.6. Checked 2026-12-06: mostly already driven by `loop-red-river`, `loop-cross-timbers` and `stretch-cr343`, so not built.

## Far (trip drives)

Twisted Sisters (RR 335/336/337) and the rest of the Hill Country, the Wichita Mountains, the Pig Trail (AR 23).

## Built from the discovery ranking (2026-12-06)

Top-ranked sections no drive used yet, grouped into five loops: `loop-melissa` (FM 545 #9, FM 2862 #45, CR 419 #86, CR 413 #58, FM 1827 #124/#131, FM 2933 #160), `loop-lake-weatherford` (#7, #17, #29, #57, #75), `loop-upper-denton` (#38, #84, #44, #20, #62), `loop-agnes` (#22, #74, #59, #76) and `loop-garner-millsap` (#68, #80). Orr Rd / FM 546 / Enloe (#12, #130, #107) left out: they only connect back as out-and-backs.
