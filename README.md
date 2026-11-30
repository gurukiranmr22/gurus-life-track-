# LifeTrack

A local Flask application for long-term goals, repeating habits and one-off intentions.

## Run

From the extracted project folder, install the dependencies and start the app.

```sh
python -m pip install -r requirements.txt
python app.py
```

Open http://127.0.0.1:5000 in a browser and create an account. LifeTrack creates its local database and signing key on startup.

## Goals and intentions

Open Goals to create or edit a long-term goal. When creating or editing an intention, select one of your goals. Its name appears on the Intentions and Today pages. Habits can be scheduled independently.

If you run this version against an existing LifeTrack database, it adds goal support on startup. Existing intentions and their completion records remain available. Open an existing intention for editing to assign it a goal.

## Run the tests

```sh
python test_lifetrack.py
```

The tests use temporary SQLite databases, synthetic accounts and a fixed Europe/London clock. The submitted test run is in `test_output.txt`, including the exact software versions used.

 counter and next-task preview keep their existing meanings.
