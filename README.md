# Argus

A local tracker for a gym split, food, water and body scans, with a weekly timetable.
Runs on any PC with Python 3.9+ installed. No other installs needed.

## Set it up

1. **Start it**: double-click `start.bat` (Windows) or run `python app.py`. It opens
   http://localhost:8766. If `python` isn't found, install Python from python.org and tick
   "Add Python to PATH".

2. **Open Settings** (the app shows a setup checklist until this is done):
   - **Profile and goals**: name, calories, protein, water.
   - **Timetable**: add blocks one by one, or upload a CSV. Click "Download CSV template"
     for the format: `day,start,end,title,note,type` with days Mon–Sun, 24h times like
     `09:00`, and type `gym`, `class` or `other`. Uploading replaces the whole timetable.
   - **Gym routines**: one routine per gym day, with the target weight for each set.
     Name each routine the same as its gym block in the timetable (e.g. "Upper A"),
     so the app knows which session is on which day.

3. **Train**: press Start on Home (or the Workouts tab). Argus fills in the routine's
   weights; type your reps and tick each set to start the rest timer, then Finish.
   Pick an earlier date on the Workouts tab to fill in a past session. Afterwards,
   "Next session" suggests new weights (up one step at 8+ reps, down one step under 6)
   and "Apply" writes them into your routines.

4. **Food photos (optional, free)**: get a Gemini API key at
   https://aistudio.google.com/apikey and paste it in Settings → Food photos. Then
   + Log food on Home has a Photo button and a describe-it box. Check the estimate, tick
   "Save meal" for things you eat often, and log. Saved meals are one tap after that, and
   photos of them use your numbers instead of a guess. Only the photo or description is
   sent to Google. On the free tier Google may review what you send, so send only food.
   You must be 18 or older to use the Gemini API.

5. **Everything else**: water on Home, weight and scans on Body. Use the date switcher on
   Home to log a past day. To use Argus on your phone, open the second address the window
   prints while on the same Wi-Fi.

Optional: a script can drop JSON files into `inbox/` to import workouts, food, water and
body entries automatically.

## Good to know
- Only one copy can run at a time. If the window says port 8766 is busy, close the other
  Argus window first.
- After changing `app.py`, close the window and start it again (a page refresh is not enough).
- Everything logged lives in `data/training.db`. Back that file up. Delete it to start fresh
  (the app re-reads `seed.json`).
