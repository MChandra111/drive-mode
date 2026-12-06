# GPX inbox

Upload `.gpx` files here (Kurviger, GPX Viewer, Google My Maps exports, etc.).
On the next push the GitHub Action turns each one into a loop, gets turn-by-turn from TomTom,
moves the file to `data/gpx/`, and redeploys the site. Edit the new loop's name or blurb in
`data/loops.json` afterwards if you like.
