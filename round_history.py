#!/usr/bin/env python3
"""
round_history.py - Build a golf history from activity files saved by the watch app.

Download a round from Garmin Connect (activity page -> the gear menu -> Export
Original), then:

    pip install fitdecode
    python round_history.py ~/Downloads/*.fit --out history

Reads every file given (or every .fit in a directory) and writes three CSVs you
can open in Excel or Numbers, rebuilt from scratch each run:

    history/rounds.csv  one row per round: score, putts, fairways, GIR, penalties
    history/holes.csv   one row per hole
    history/shots.csv   one row per stroke: hole, stroke number and how far it went
                        (app 2.0+; rounds from 1.x list clubs instead)

Keep your downloaded .fit files in one folder and re-run this after each round.
"""
import argparse
import csv
import glob
import json
import math
import os
import statistics
import sys

import fitdecode

# Mirrors CLUB_NAMES in app/source/Clubs.mc: the FIT file stores the position.
CLUBS = ["Dr", "3W", "5W", "Hy", "4i", "5i", "6i", "7i", "8i", "9i", "PW", "GW", "SW", "LW", "Putter"]
FAIRWAY = {0: "", 1: "hit", 2: "left", 3: "right"}
COURSES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "app", "resources", "courses")


def load_courses():
    """Load any local course JSON files: name -> (centre lat/lon, {hole: par})."""
    out = {}
    if not os.path.isdir(COURSES):
        return out
    for f in sorted(glob.glob(os.path.join(COURSES, "*.json"))):
        holes = json.load(open(f))["holes"]
        tees = [h["tee"] for h in holes if "tee" in h]
        if not tees:
            continue
        centre = (sum(t[0] for t in tees) / len(tees) / 1e6, sum(t[1] for t in tees) / len(tees) / 1e6)
        out[os.path.basename(f)[:-5].capitalize()] = (centre, {h["n"]: h["par"] for h in holes})
    return out


def nearest_course(courses, lat, lon):
    def km(c):
        return 6371 * math.hypot(math.radians(lat - c[0]), math.radians(lon - c[1]) * math.cos(math.radians(c[0])))
    name = min(courses, key=lambda n: km(courses[n][0]), default=None)
    return name if name and km(courses[name][0]) < 3 else None


def value(frame, name):
    try:
        return frame.get_value(name)
    except KeyError:
        return None


def read_round(path, seen=None):
    """Return (round, holes, shots) for one activity, or None if it isn't ours.
    Custom field names found are added to `seen`, to explain a file we can't read."""
    holes, shots, session, start, where = [], [], {}, None, None
    last_shot, undone, orphans = None, 0, 0
    strokes, last_stroke = {}, None   # (hole, number) -> (time, lat, lon), app 2.0+
    with fitdecode.FitReader(path) as fit:
        for frame in fit:
            if not isinstance(frame, fitdecode.FitDataMessage):
                continue
            if seen is not None:
                for field in frame.fields:
                    if getattr(field, "is_dev", False):
                        seen.add(f"{frame.name}.{field.name}")
            if frame.name == "lap" and value(frame, "hole"):
                lap = {
                    "hole": value(frame, "hole"),
                    "score": value(frame, "score"),
                    "putts": value(frame, "putts"),
                    "fairway": FAIRWAY.get(value(frame, "fairway"), ""),
                    "penalties": value(frame, "penalties"),
                    "shots_marked": value(frame, "strokes_counted") or value(frame, "shots_marked"),
                }
                # Stopping the recording writes one last lap that repeats the
                # previous hole's values (app versions up to 1.5.2): skip it.
                if not holes or {k: v for k, v in lap.items()} != holes[-1]:
                    holes.append(lap)
            elif frame.name == "record":
                if where is None and value(frame, "position_lat") is not None:
                    where = (value(frame, "position_lat") * 180 / 2 ** 31, value(frame, "position_long") * 180 / 2 ** 31)
                hole_no, number = value(frame, "stroke_hole"), value(frame, "stroke_number")
                if hole_no and number:
                    # Each counted stroke sits on a couple of records; the first one's
                    # position is where it was hit. An undone stroke is written again.
                    key = (hole_no, number, value(frame, "stroke_undone"))
                    if key != last_stroke:
                        if key[2]:
                            strokes.pop((hole_no, number), None)
                            undone += 1
                        elif value(frame, "position_lat") is not None:
                            strokes[(hole_no, number)] = (value(frame, "timestamp"),
                                                          value(frame, "position_lat") * 180 / 2 ** 31,
                                                          value(frame, "position_long") * 180 / 2 ** 31)
                    last_stroke = key
                else:
                    last_stroke = None
                club, distance = value(frame, "shot_club"), value(frame, "shot_distance")
                void = value(frame, "shot_undone")
                if club and distance:
                    # The same shot sits on a couple of records; keep it once.
                    shot = (club, distance, void)
                    if shot != last_shot:
                        name = CLUBS[club - 1] if club <= len(CLUBS) else str(club)
                        if void:
                            # Undone on the watch: drop the shot it cancels.
                            match = next((i for i in range(len(shots) - 1, -1, -1)
                                          if shots[i]["club"] == name and shots[i]["distance_m"] == distance), None)
                            if match is None:
                                orphans += 1
                            else:
                                del shots[match]
                                undone += 1
                        else:
                            shots.append({
                                "time": value(frame, "timestamp"),
                                "club": name,
                                "distance_m": distance,
                            })
                    last_shot = shot
                else:
                    last_shot = None
            elif frame.name == "session":
                start = value(frame, "start_time")
                session = {
                    "score": value(frame, "total_score"),
                    "putts": value(frame, "total_putts"),
                    "fairways_hit": value(frame, "fairways_hit"),
                    "gir": value(frame, "greens_in_reg"),
                    "sport": value(frame, "sport"),
                    "minutes": round((value(frame, "total_elapsed_time") or 0) / 60),
                }
    if not holes:
        return None

    # App 2.0+: how far each stroke went, from where it was hit to where the next
    # stroke on the same hole was. The last stroke on a hole (usually a putt) has none.
    for (hole_no, number), (when, lat, lon) in sorted(strokes.items()):
        nxt = strokes.get((hole_no, number + 1))
        dist = None
        if nxt:
            dist = round(6371008.8 * math.hypot(math.radians(nxt[1] - lat),
                                               math.radians(nxt[2] - lon) * math.cos(math.radians(lat))))
        shots.append({"time": when, "hole": hole_no, "stroke": number, "club": "", "distance_m": dist})

    date = start.date().isoformat() if start else os.path.basename(path)
    courses = load_courses()
    course = nearest_course(courses, *where) if where else None
    pars = courses[course][1] if course else {}
    for h in holes:
        h["par"] = pars.get(h["hole"])
        h["to_par"] = h["score"] - h["par"] if h["score"] and h["par"] else None
        # You can't hole out in as many strokes as putts (bar a hole-in-one).
        h["check"] = ("strokes <= putts" if h["score"] and h["putts"] and h["score"] <= h["putts"]
                      else "fewer strokes than counted" if h["score"] and (h["shots_marked"] or 0) > h["score"]
                      else "")
    for s in shots:
        if s.get("hole"):
            s["par"] = pars.get(s["hole"])
    holes.sort(key=lambda h: h["hole"])
    par = sum(h["par"] for h in holes if h["par"]) or None
    rnd = {
        "date": date,
        "course": course or "",
        "holes": len(holes),
        "score": session.get("score") or sum(h["score"] or 0 for h in holes),
        "par": par,
        "to_par": (session.get("score") or sum(h["score"] or 0 for h in holes)) - par if par else None,
        "putts": session.get("putts") or sum(h["putts"] or 0 for h in holes),
        "fairways_hit": session.get("fairways_hit"),
        "gir": session.get("gir"),
        "penalties": sum(h["penalties"] or 0 for h in holes),
        "shots_tracked": len(shots),
        "shots_undone": undone,
        "minutes": session.get("minutes"),
        "sport": session.get("sport"),
        "file": os.path.basename(path),
    }
    for h in holes:
        h["date"] = date
    for s in shots:
        s["date"] = date
        s["time"] = s["time"].isoformat() if s["time"] else ""
    if orphans:
        print(f"  {os.path.basename(path)}: {orphans} undo marker(s) matched no shot")
    return rnd, holes, shots


def write_csv(path, rows, columns):
    with open(path, "w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="+", help=".fit files, or folders holding them")
    ap.add_argument("--out", default="history", help="output folder (default: history)")
    a = ap.parse_args()

    files = []
    for p in a.paths:
        files += sorted(glob.glob(os.path.join(p, "*.[fF][iI][tT]"))) if os.path.isdir(p) else [p]
    rounds, holes, shots, skipped = [], [], [], []
    for path in files:
        seen = set()
        try:
            parsed = read_round(path, seen)
        except Exception as ex:
            skipped.append(f"{os.path.basename(path)}: {ex}")
            continue
        if parsed is None:
            found = ", ".join(sorted(seen)) or "none"
            skipped.append(f"{os.path.basename(path)}: no per-hole data (custom fields in it: {found})")
            continue
        rounds.append(parsed[0])
        holes += parsed[1]
        shots += parsed[2]

    if skipped:
        print("Skipped:")
        for s in skipped:
            print("  ", s)
    if not rounds:
        print("No rounds found.")
        return 1

    rounds.sort(key=lambda r: r["date"])
    os.makedirs(a.out, exist_ok=True)
    write_csv(os.path.join(a.out, "rounds.csv"), rounds,
              ["date", "course", "holes", "score", "par", "to_par", "putts", "fairways_hit", "gir", "penalties",
               "shots_tracked", "shots_undone", "minutes", "file"])
    write_csv(os.path.join(a.out, "holes.csv"), holes,
              ["date", "hole", "par", "score", "to_par", "putts", "fairway", "penalties", "shots_marked", "check"])
    write_csv(os.path.join(a.out, "shots.csv"), shots, ["date", "time", "hole", "par", "stroke", "club", "distance_m"])

    print(f"\n{len(rounds)} round(s), {len(holes)} holes, {len(shots)} tracked shots -> {a.out}/")
    print("\n Date         Course        Holes  Score  +/-  Putts  FIR  GIR  Pen")
    for r in rounds:
        diff = f"{r['to_par']:+d}" if r["to_par"] is not None else "-"
        print(f" {r['date']:<12} {r['course'] or '?':<12} {r['holes']:>5}  {r['score'] or '-':>5}  {diff:>3}"
              f"  {r['putts'] or '-':>5}"
              f"  {r['fairways_hit'] if r['fairways_hit'] is not None else '-':>3}"
              f"  {r['gir'] if r['gir'] is not None else '-':>3}  {r['penalties']:>3}")

    flagged = [h for h in holes if h["check"]]
    if flagged:
        print("\n Holes to check:")
        for h in flagged:
            print(f"   {h['date']} hole {h['hole']}: {h['score']} strokes, {h['putts']} putts,"
                  f" {h['shots_marked']} shots marked - {h['check']}")

    tee_shots = sorted(s["distance_m"] for s in shots
                       if s.get("stroke") == 1 and (s.get("par") or 0) >= 4 and s["distance_m"])
    if tee_shots:
        print(f"\n Tee shots on par 4s and 5s: typical {round(statistics.median(tee_shots))} m"
              f" ({len(tee_shots)} shots, {tee_shots[0]}-{tee_shots[-1]} m, including roll)")

    by_club = {}
    for s in [s for s in shots if s["club"]]:
        by_club.setdefault(s["club"], []).append(s["distance_m"])
    if by_club:
        print("\n Club    Shots  Typical  Range (m, including roll)")
        for club in CLUBS:
            d = sorted(by_club.get(club, []))
            if d:
                print(f" {club:<6} {len(d):>6}  {round(statistics.median(d)):>7}  {d[0]}-{d[-1]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
