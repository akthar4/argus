# Argus

A local tracker for a gym split, food, water and body scans, with a weekly timetable.
Runs on any PC with Python 3.9+ installed. No other installs needed.

## Set it up for someone (about 10 minutes)

1. **Copy this whole folder** and rename it, e.g. `argus-sam`.

2. **Edit `seed.json`** with their name and daily goals:
   ```json
   {"settings": {"name": "Sam", "kcal_target": 2200, "protein_target": 120, "water_target_ml": 3000}}
   ```
   This file is only read the first time the app starts. To change goals later, use the Nutrition tab.

3. **Edit `plan.json`** with their timetable. Each block is one line:
   ```
   [day, start, end, "Title", "Room or note", "kind"]
   ```
   - `day`: 0 = Monday … 6 = Sunday
   - `start` / `end`: hours in 24h time, halves allowed (`17.5` = 5:30pm)
   - `kind`: `"gym"` (red), `"class"` (grey) or `"other"` (yellow)

   `rotation` says which gym session falls on which day, using the same day numbers,
   e.g. `{"0": "Upper A", "3": "Lower A"}`. The titles must match the routine names in step 4.

4. **Add their routines** (the exercises and target weights for each gym day) as
   `inbox/routines.json`:
   ```json
   {"routines": [
     {"id": "upper-a", "title": "Upper A", "exercises": [
       {"title": "Bench Press (Barbell)", "sets": [{"weight_kg": 40}, {"weight_kg": 40}]},
       {"title": "Lat Pulldown (Cable)", "sets": [{"weight_kg": 35}, {"weight_kg": 35}]}
     ]}
   ]}
   ```
   If they use Hevy and Claude, Claude can write this file (and their finished workouts) for them.

5. **Start it**: double-click `start.bat` (Windows) or run `python app.py`. It opens
   http://localhost:8766. If `python` isn't found, install Python from python.org and tick
   "Add Python to PATH".

## Good to know
- Only one copy can run at a time. If the window says port 8766 is busy, close the other
  Argus window first.
- After changing `app.py`, close the window and start it again (a page refresh is not enough).
  Changes to `plan.json` show up on refresh.
- Everything logged lives in `data/training.db`. Back that file up. Delete it to start fresh
  (the app re-reads `seed.json`).
- On a phone on the same Wi-Fi, open the second address the window prints.
