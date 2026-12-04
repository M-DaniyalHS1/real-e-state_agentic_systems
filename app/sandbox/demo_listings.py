"""Extra demo listings: about 400 made-up properties, so the chat has real answers.

What it does: the normal sandbox (app/sandbox/seed.py) has only 25 listings,
so most customer questions ("120 gaz ka ghar Lahore mein 3 crore tak") found
nothing and the assistant kept saying "abhi available nahi hai". This file
adds a much bigger, made-up stock of listings from
app/sandbox/data/demo_properties.json:

  * 31 areas in Karachi, Lahore, Islamabad and Rawalpindi
    (e.g. DHA Phase 8, PECHS, North Nazimabad, Johar Town, Model Town,
    G-13, F-11, Bahria Town Islamabad, Bahria Town Phase 8, plus the 15 areas we already had)
  * in every area: houses for sale and rent, flats for sale and rent,
    plots, a shop for rent and an office for sale, at believable prices
  * a few are already sold or rented, so "not available" answers still happen

The extra listings have ids P-101 to P-503, so they never clash with the
normal P-001 to P-025. They are kept OUT of the normal seed on purpose: the
automatic tests count on the 25 normal listings staying exactly as they are.

How to use (from the project folder):

    python -m app.sandbox.demo_listings            # add the demo listings (safe to run again)
    python -m app.sandbox.demo_listings --remove   # take them out again

Everything here is fictional. No real property, price or person.
"""
# argparse reads the --remove flag typed on the command line.
import argparse
# json reads the listings file.
import json
# resources finds the data file inside the app folder, wherever the project is.
from importlib import resources

# Engine = the database connection; select/delete build database questions.
from sqlalchemy import Engine, delete, select
# Session = an open conversation with the database.
from sqlalchemy.orm import Session

# The real database (from GAT_DATABASE_URL) and "create the tables if missing".
from app.db import get_engine, init_db
# The tables we touch: listings, and viewings (which may point at a listing).
from app.models import Appointment, Property
# The normal sandbox loader: staff must exist before listings can name them.
from app.sandbox.seed import seed_engine

# The data file's name inside app/sandbox/data/.
# EDIT HERE (or edit the JSON file itself) to change the demo listings.
DATA_FILE = "demo_properties.json"


def load_rows() -> list[dict]:
    """Read every demo listing from app/sandbox/data/demo_properties.json."""
    # Open the file that ships with the app and turn its text into a list of dictionaries.
    return json.loads(resources.files("app.sandbox").joinpath(f"data/{DATA_FILE}").read_text("utf-8"))


def add(engine: Engine) -> dict[str, int]:
    """Put the demo listings into the database. Listings already there are left as they are."""
    # First make sure the tables and the normal sandbox (staff, 25 listings...) exist.
    seed_engine(engine)
    # Open a conversation with the database.
    with Session(engine) as session:
        # The ids of every listing already in the database.
        existing = set(session.execute(select(Property.id)).scalars())
        # Build a database row for each demo listing that is not there yet.
        rows = [Property(**row) for row in load_rows() if row["id"] not in existing]
        # Add them all at once and save.
        session.add_all(rows)
        session.commit()
        # How many are in the database now, in total.
        total = len(list(session.execute(select(Property.id)).scalars()))
    # Report what happened, e.g. {"added": 390, "already_there": 0, "listings_in_total": 415}.
    return {"added": len(rows), "already_there": len(load_rows()) - len(rows), "listings_in_total": total}


def remove(engine: Engine) -> dict[str, int]:
    """Take the demo listings out again. The normal 25 listings are never touched."""
    # Make sure the tables exist (so this works even on an empty database).
    init_db(engine)
    # The ids of the demo listings (P-101 and up).
    ids = {row["id"] for row in load_rows()}
    # Open a conversation with the database.
    with Session(engine) as session:
        # Demo listings that have a viewing booked on them: deleting those would leave
        # the viewing pointing at nothing, so they stay and we say so.
        booked = set(session.execute(select(Appointment.property_id)
                                     .where(Appointment.property_id.in_(ids))).scalars())
        # Everything else can go.
        gone = ids - booked
        # Delete those listings and save.
        session.execute(delete(Property).where(Property.id.in_(gone)))
        session.commit()
    # Report what happened, e.g. {"removed": 388, "kept_because_viewing_booked": 2}.
    return {"removed": len(gone), "kept_because_viewing_booked": len(booked)}


def main() -> None:
    """Read the command-line flag and add (or remove) the demo listings."""
    # The one optional flag: --remove.
    parser = argparse.ArgumentParser(description="Add (or remove) about 390 made-up demo listings.")
    parser.add_argument("--remove", action="store_true", help="take the demo listings out again")
    args = parser.parse_args()
    # Use the real database from GAT_DATABASE_URL / .env.
    engine = get_engine()
    # Do what was asked and print the result.
    print(remove(engine) if args.remove else add(engine))


# Run main() only when this file is started directly (python -m app.sandbox.demo_listings).
if __name__ == "__main__":
    main()
