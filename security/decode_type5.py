
#!/usr/bin/env python3
import os
import sys

from passlib.hash import md5_crypt

WORDLIST_FILE = "/mnt/c/Users/shicks/OneDrive - Barrick Gold Corporation/Documents/Python_Scripts/network-automation/wordlist"  # file in the same directory, one candidate per line

def try_wordlist(hash_str: str, wordlist_path: str) -> str | None:
    """
    Try each word (one per line) against the given Type 5 (md5-crypt) hash.
    Returns the matching password if found, otherwise None.
    """
    if not os.path.isfile(wordlist_path):
        raise FileNotFoundError(f"Wordlist not found: {wordlist_path}")

    # Optional: show approximate line count for a tiny progress indicator
    try:
        total = sum(1 for _ in open(wordlist_path, "r", encoding="utf-8", errors="ignore"))
    except Exception:
        total = None

    checked = 0
    with open(wordlist_path, "r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            candidate = line.strip()
            if not candidate:
                continue
            if md5_crypt.verify(candidate, hash_str):
                return candidate

            checked += 1
            # Light progress dots every 1000 tries (doesn't slow things down much)
            if total and checked % 1000 == 0:
                print(f"\rChecked {checked}/{total}...", end="", flush=True)

    return None

def main():
    hash_str = input("Enter Cisco Type 5 hash (e.g., $1$salt$digest): ").strip()

    # Quick validation
    if not hash_str.startswith("$1$") or hash_str.count("$") < 2:
        print("\033[1;33m[WARN]\033[0m This doesn't look like an md5-crypt ($1$...) hash.")
        # Continue anyway—some platforms format slightly differently

    try:
        found = try_wordlist(hash_str, WORDLIST_FILE)
        print()  # newline after any progress prints
        if found:
            print(f"\033[1;32m[FOUND]\033[0m Password: \033[1;31m{found}\033[0m")
            sys.exit(0)
        else:
            print("\033[1;33m[NOT FOUND]\033[0m No match in the 'wordlist' file.")
            sys.exit(1)
    except Exception as e:
        print(f"\033[1;31m[ERROR]\033[0m {e}")
        sys.exit(2)

if __name__ == "__main__":
    main()
