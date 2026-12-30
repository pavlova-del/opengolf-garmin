# OpenGolf — Garmin Connect IQ Golf GPS & Scorecard

OpenGolf is a lightweight, open-data golf GPS rangefinder, hole map viewer, stroke counter, and scorecard for Garmin watches. It loads **any golf course in the world** mapped on OpenStreetMap and caches courses offline on the watch.

## Features

- **Worldwide Course Loading (Hybrid)**
  - **Find Nearby (GPS)**: Uses your watch's GPS + phone connection to discover golf courses within 30 km and download them directly to your watch.
  - **Search by Name**: Enter any golf course name (e.g. *Pebble Beach*, *St Andrews*, *Royal Melbourne*) in the Garmin Connect app settings to pre-load courses before you arrive.
  - **Zero-Config Direct OSM Mode**: Works out of the box with no server required — fetches compact (~10 KB) OpenStreetMap hole & green data for Front / Middle / Back distances, par, tee-strip auto-advance, and a GPS schematic view.
  - **Optional Course Map Server Mode**: Point the *Course Map Server URL* setting at an OpenGolf API server (`server/app.py`) to download full color-coded vector hole maps (rough, fairways, bunkers, water hazards, tees, greens, interactive target marker, and automatic approach close-ups).
  - **Offline Course Cache**: Stores up to 5 courses (and their per-hole maps) in watch flash storage so rounds work 100% offline with zero phone dependency on the course.
- **Responsive Multi-Device UI**: Scales across 36 modern round Garmin watch models (218×218 to 454×454) — Forerunner 165/255/265/570/955/965/970, Fenix 7/8, Epix 2/Pro, Venu 3/3s, Vivoactive 5/6, and Approach S50/S70/S72.
- **Metres & Yards**: Automatically matches your watch's distance unit setting, or override to Metres / Yards in Connect IQ settings.
- **Smart On-Course Workflow**:
  - Front / Middle / Back green distances with GPS accuracy indicator.
  - Press **START** to count each stroke (logged to the FIT activity track for post-round shot-distance analysis with `round_history.py`).
  - Automatic hole advancement once you've visited the green (or scored the hole) and settled on the next unplayed tee (toggleable in settings).
  - Step-by-step hole scorecard (Score, Putts, Fairway Hit/Left/Right, Penalties) with FIR/GIR totals and Garmin Connect FIT activity summary & lap stats.
  - Lightweight Watch Face Glance showing live round score and course name.

## Project Structure

- `app/` — Garmin Connect IQ watch app (Monkey C source, resources, settings, FIT contributions, device launcher icons)
- `server/` — Deployable OpenGolf Course API server (`app.py`, `Dockerfile`, `requirements.txt`, `test_server.py`)
- `extract_course.py` — OpenStreetMap geometry & vector hole-map extractor shared by the CLI and API server
- `round_history.py` — Export saved Garmin `.fit` golf activities into CSV round/hole/shot logs

## Building & Testing the Watch App

Requires the [Garmin Connect IQ SDK](https://developer.garmin.com/connect-iq/sdk/) and a developer key (`~/.garmin/developer_key.der`).

```bash
SDK=$(cat ~/Library/Application\ Support/Garmin/ConnectIQ/current-sdk.cfg)

# Build for a single device (strict type checking)
"$SDK/bin/monkeyc" -f app/monkey.jungle -d fr255 -o app/bin/OpenGolf.prg \
  -y ~/.garmin/developer_key.der -l 3 -w

# Run Monkey C unit tests in the Connect IQ simulator
"$SDK/bin/monkeyc" -f app/monkey.jungle -d fr255 -o app/bin/OpenGolfTest.prg \
  -y ~/.garmin/developer_key.der -l 3 -w --unit-test
"$SDK/bin/monkeydo" app/bin/OpenGolfTest.prg fr255 -t

# Export release .iq package for the Connect IQ Store (all 36 watches)
"$SDK/bin/monkeyc" -f app/monkey.jungle -e -r -o app/bin/OpenGolf.iq \
  -y ~/.garmin/developer_key.der -l 3 -w
```

## Deploying the Optional Course Map API Server

The watch app works worldwide out of the box via OpenStreetMap Overpass/Nominatim. To enable full color-coded vector hole maps (fairways, bunkers, water hazards, approach zoom), host `server/app.py` behind HTTPS (e.g. Fly.io, Render, Railway, Cloud Run, or Docker) and set its URL in **Course Map Server URL** in the Garmin Connect app settings (or bake your production URL as the default in `app/resources/settings/properties.xml`).

```bash
# Run locally
python3 server/app.py --port 8080

# Run server tests
python3 -m unittest discover -s server -p "test_*.py" -v

# Build and run with Docker
docker build -f server/Dockerfile -t opengolf-api .
docker run -p 8080:8080 -v opengolf-cache:/data/cache opengolf-api
```

## Connect IQ Store Publishing Checklist

1. **Upload package**: Submit `app/bin/OpenGolf.iq` in the [Garmin Connect IQ Developer Dashboard](https://apps.garmin.com/developer/dashboard).
2. **Version**: Match the store listing version with `APP_VERSION` in `app/source/GolfApp.mc` (`3.1.1`).
3. **Default Map Server URL (optional)**: If you host a public instance of `server/app.py`, set `<property id="apiBaseUrl" type="string">https://your-domain.example</property>` in `app/resources/settings/properties.xml` before exporting `.iq` so all public users get full hole maps automatically.
4. **Store Listing & Attribution**: Include `Map data © OpenStreetMap contributors (ODbL)` in the Connect IQ Store description (also shown in the watch's **About** screen).
5. **Privacy Note**: OpenGolf sends your GPS coordinates or typed search text only when you explicitly request nearby/searched courses, directly to OpenStreetMap (or your configured Course Map Server). Once a day, when the app is open and the phone is connected, it also sends a random ID made up by the app, the app version and the watch model, so the map server can count users. Only totals are published, and **Anonymous User Count** in the settings turns it off. It never sends your name, your watch's own ID, scores or GPS track, and there are no user accounts.

## Data License

Golf course geometry and map data © [OpenStreetMap](https://www.openstreetmap.org/copyright) contributors, available under the Open Database License (ODbL).

Some holes that OpenStreetMap has only as a line get a map drawn from free satellite photos (`server/drawn/`): the fairway is approximate, the green is a standard circle with a middle distance only, and bunkers are missing. Ponds and pars that OpenStreetMap lacks can be filled in too. `tools/draw_maps.py` drafts these files, and each draft is checked by eye before it is added. Anything mapped on OpenStreetMap replaces these shapes. They are released under the ODbL and contain modified Copernicus Sentinel data and Vicmap tree cover © State of Victoria (CC BY 4.0).
