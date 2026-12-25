"""Regenerate or verify the published qualification forecast.

Run after every results update (scrape, validation fix, rankings recalculation), after changing
upcoming events in client/lib/active-tournaments.ts or client/lib/qualifiers.json, and after
editing server/forecasting/qualification_model.py:

    python3 scripts/update_forecast.py            # rewrite client/lib/qualification-forecast.json
    python3 scripts/update_forecast.py --check    # exit 1 if the published forecast is stale

The deploy workflow runs --check, so stale odds can't reach production.

Player pages show each change from the odds published before the latest event, taken from the
existing forecast file (a rerun after the same event keeps that baseline). If the local file
was already regenerated after a new event before the previous forecast was published, pass the
published one:

    git show origin/main:client/lib/qualification-forecast.json > /tmp/published.json
    python3 scripts/update_forecast.py --baseline /tmp/published.json

Model changes ship with the next event. Rerun this script with the changed model before saving
that event: the rerun keeps the published baseline, and its odds become the baseline for the
event, so the changes players see come from the event alone.

To publish odds that moved between events (say an event was added), measure the changes from
the published odds and say why they moved; player pages read "Up 3 points since <reason>":

    python3 scripts/update_forecast.py --baseline /tmp/published.json --rebaseline "Bungoma Open was added"
"""
import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from server.forecasting import qualification_model as model  # noqa: E402

OUTPUT = os.path.join(ROOT, "client", "lib", "qualification-forecast.json")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="verify instead of regenerating")
    parser.add_argument("--baseline", help="published forecast to measure changes from (default: the existing file)")
    parser.add_argument("--rebaseline", metavar="REASON",
                        help="measure changes from the baseline's own odds, shown as 'since REASON'")
    args = parser.parse_args()

    if args.check:
        try:
            with open(OUTPUT) as f:
                published = json.load(f)
        except FileNotFoundError:
            problems = [f"{os.path.relpath(OUTPUT, ROOT)} is missing"]
        else:
            problems = model.check_forecast(published)
        if problems:
            print("Qualification forecast is stale:", file=sys.stderr)
            for problem in problems:
                print(f"  - {problem}", file=sys.stderr)
            print("Run: python3 scripts/update_forecast.py", file=sys.stderr)
            sys.exit(1)
        print("Qualification forecast is current.")
        return

    previous = None
    baseline = args.baseline or (OUTPUT if os.path.exists(OUTPUT) else None)
    if baseline:
        with open(baseline) as f:
            previous = json.load(f)
    try:
        if args.rebaseline and not previous:
            sys.exit("--rebaseline needs a forecast to measure from")
        forecast = model.build_forecast(previous=previous, since=args.rebaseline)
    except model.StaleInputs as e:
        sys.exit(f"Can't build the forecast: {e}")
    with open(OUTPUT, "w") as f:
        json.dump(forecast, f, indent=1, sort_keys=True)
        f.write("\n")
    summary = ", ".join(
        f"{category} {len(c['players'])} players, line {c['cutoff'][1]}" for category, c in forecast["categories"].items()
    )
    print(f"Wrote {os.path.relpath(OUTPUT, ROOT)}: after {forecast['after']['name']}, "
          f"{len(forecast['remaining'])} events left; {summary}")


if __name__ == "__main__":
    main()
