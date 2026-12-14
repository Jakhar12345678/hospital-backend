#!/usr/bin/env python3
"""Add a clinic-authorized doctor through the private authenticated Zivo API."""
from datetime import datetime
import getpass
import re
import sys
import warnings
import httpx

BASE = "http://127.0.0.1:8012"
DAYS = "monday tuesday wednesday thursday friday saturday sunday".split()


class Stop(Exception):
    pass


def schedule(value):
    if not value or value.casefold() == "closed":
        return "Closed"
    parts = re.split(r"\s*[-–]\s*", value.strip().upper())
    if len(parts) != 2 or not all(re.fullmatch(r"(?:0?[1-9]|1[0-2])(?::[0-5][0-9])?\s*(?:AM|PM)", p) for p in parts):
        raise ValueError()
    def parse(p):
        p = p.replace(" ", "")
        return datetime.strptime(p, "%I:%M%p" if ":" in p else "%I%p")
    start, stop = map(parse, parts)
    if stop <= start:
        raise ValueError()
    return f"{start:%I:%M %p} - {stop:%I:%M %p}"


def doctors(client, headers, city, hospital):
    response = client.get("/api/doctors", params={"city": city, "hospital_name": hospital, "include_pending": "true"}, headers=headers)
    if response.status_code == 403:
        raise Stop("Hospital PIN or saved clinic name/city did not match. Nothing saved by this run.")
    if response.status_code != 200 or not isinstance(response.json(), list):
        raise Stop(f"Doctor list unavailable (HTTP {response.status_code}). Check before retrying.")
    return response.json()


def existing(rows, name):
    return [r for r in rows if isinstance(r, dict) and str(r.get("name", "")).strip().casefold() == name.casefold()]


def submit(client, headers, payload):
    city, hosp, name = (payload[k] for k in ("city", "hospital_name", "name"))
    if existing(doctors(client, headers, city, hosp), name):
        raise Stop("This doctor already exists. No duplicate created.")
    response = client.post("/api/doctor/add", headers=headers, json=payload)
    if response.status_code != 200 or response.json().get("status") != "success":
        raise Stop(f"Doctor save did not confirm (HTTP {response.status_code}). Check before retrying.")
    rows = existing(doctors(client, headers, city, hosp), name)
    if len(rows) != 1 or rows[0].get("opd_fees") != payload["opd_fees"]:
        raise Stop("Save returned success, but verification was inconclusive. Do not retry.")
    print("Doctor saved and verified. No payment was created.")


def main():
    if len(sys.argv) != 2 or not sys.stdin.isatty():
        sys.exit("Open AWS Session Manager in an interactive terminal. Nothing saved.")
    hospital = sys.argv[1].strip()
    warnings.simplefilter("error", getpass.GetPassWarning)
    try:
        city = input("Clinic's saved city: ").strip()
        pin = getpass.getpass("Hospital PIN (hidden): ")
        if not all((city, hospital, pin)):
            raise Stop("City, clinic and hospital PIN are required. Nothing saved.")
        headers = {"X-Hospital-Pin": pin}
        with httpx.Client(base_url=BASE, timeout=8, trust_env=False) as client:
            rows = doctors(client, headers, city, hospital)
            name = input("Doctor's actual display name: ").strip()
            if existing(rows, name):
                raise Stop("This doctor already exists. No duplicate created.")
            speciality = input("Doctor's speciality: ").strip()
            fee = input("Approved OPD fee in whole rupees: ").strip()
            duration = input("Average minutes per consultation: ").strip()
            if not name or not speciality or not fee.isascii() or not fee.isdigit() or not 0 < int(fee) <= 100000:
                raise Stop("Enter a real name, speciality and positive whole-rupee OPD fee. Nothing saved.")
            if not duration.isascii() or not duration.isdigit() or not 1 <= int(duration) <= 240:
                raise Stop("Consultation duration must be 1 to 240 minutes. Nothing saved.")
            doctor_pin = getpass.getpass("Doctor login PIN (hidden): ")
            if not re.fullmatch(r"[0-9]{4,12}", doctor_pin):
                raise Stop("Doctor login PIN must have 4 to 12 digits. Nothing saved.")
            print("Enter one approved shift per day (like 9AM - 1PM). Press Enter for closed days.")
            timings = {}
            for day in DAYS:
                while True:
                    value = input(day.capitalize() + ": ")
                    try:
                        timings[day] = schedule(value)
                        break
                    except ValueError:
                        print("Enter a valid start and end time, or press Enter for closed.")
            if all(t == "Closed" for t in timings.values()):
                raise Stop("No working day entered. Nothing saved.")
            if input("Type SAVE to add this doctor to the selected clinic: ").strip() != "SAVE":
                raise Stop("Canceled. Nothing saved.")
            submit(client, headers, dict(city=city, hospital_name=hospital, name=name, speciality=speciality,
                opd_fees=int(fee), avg_time_per_patient=int(duration), doctor_pin=doctor_pin, opd_timing=timings))
    except Stop as exc:
        sys.exit(str(exc))
    except (KeyboardInterrupt, EOFError, getpass.GetPassWarning, Exception):
        sys.exit("Could not complete or verify the request. Check before retrying.")


if __name__ == "__main__":
    main()
