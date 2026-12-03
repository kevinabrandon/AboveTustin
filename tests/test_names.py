import pytest

from abovetustin.post.names import tidy_description, tidy_owner

# Owners as the FAA registry (and so readsb) spells them, seen on a live receiver.
OWNERS = [
    ("REACH AIR MEDICAL SERVICES LLC", "Reach Air Medical Services"),
    ("SOUTHWEST AIRLINES CO", "Southwest Airlines"),
    ("FEDERAL EXPRESS CORPORATION", "Federal Express"),
    ("UNITED AIRLINES INC", "United Airlines"),
    ("UMB BANK NA TRUSTEE", "UMB Bank NA Trustee"),
    ("WELLS FARGO BANK NORTHWEST NA TRUSTEE", "Wells Fargo Bank Northwest NA Trustee"),
    ("ALPHA INTERNATIONAL AIRCRAFT INC", "Alpha International Aircraft"),
    ("NETJETS SALES INC", "Netjets Sales"),
    ("UNIVERSITY OF THE PACIFIC", "University of the Pacific"),
    ("DEPARTMENT OF THE AIR FORCE", "Department of the Air Force"),
    ("US CUSTOMS AND BORDER PROTECTION", "US Customs and Border Protection"),
    ("JSX AIR LLC", "JSX Air"),
    ("TVPX AIRCRAFT SOLUTIONS INC TRUSTEE", "TVPX Aircraft Solutions Trustee"),
    ("O'HARE-SMITH AVIATION LLC", "O'Hare-Smith Aviation"),
    ("SMITH JOHN III", "Smith John III"),
    ("ACME CO INC", "Acme"),
    ("LLC", "LLC"),  # never strip the whole name
    ("Already Tidy Air", "Already Tidy Air"),
    ("", None),
    (None, None),
]


@pytest.mark.parametrize(("raw", "tidy"), OWNERS)
def test_tidy_owner(raw, tidy):
    assert tidy_owner(raw) == tidy


DESCRIPTIONS = [
    ("BOEING 737 MAX 8", "Boeing 737 MAX 8"),
    ("AIRBUS HELICOPTERS EC-135/635", "Airbus Helicopters EC-135/635"),
    ("CESSNA 172 Skyhawk", "Cessna 172 Skyhawk"),
    ("EMBRAER ERJ-170-200 (long wing)", "Embraer ERJ-170-200 (long wing)"),
    ("PILATUS PC-12", "Pilatus PC-12"),
    ("SWEARINGEN Metro", "Swearingen Metro"),
    ("BELL 429 GlobalRanger", "Bell 429 GlobalRanger"),
    ("AIRBUS A-320neo", "Airbus A-320neo"),
    ("DE HAVILLAND DHC-8-400 Dash 8", "De Havilland DHC-8-400 Dash 8"),
    ("", None),
    (None, None),
]


@pytest.mark.parametrize(("raw", "tidy"), DESCRIPTIONS)
def test_tidy_description(raw, tidy):
    assert tidy_description(raw) == tidy
