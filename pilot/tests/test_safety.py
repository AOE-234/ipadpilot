import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from device import is_risky

RISKY = ["DeleteButton", "Delete App", "Remove App", "Remove from Home Screen", "Remove", "Buy", "Get",
         "Install", "Subscribe", "Send", "Erase All Content and Settings", "Sign Out", "delete_button",
         "Apple Pay", "Place Order", "Pay $4.99"]
SAFE = ["Done", "Edit", "Settings", "Safari", "Calculator", "Getting Started", "Sender", "Payload Viewer",
        "Removed items", "Share", "Notes", "Budget", "Forget"]

def test_risky():
    missed = [l for l in RISKY if not is_risky(l)]
    assert not missed, missed

def test_safe():
    flagged = [l for l in SAFE if is_risky(l)]
    assert not flagged, flagged

if __name__ == "__main__":
    test_risky(); test_safe(); print("safety label tests passed")
