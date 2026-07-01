
def cisco_type7_decode(encoded: str) -> str:
    """
    Decode a Cisco Type 7 password (Vigenère-like reversible obfuscation).

    Args:
        encoded: The Type 7 encoded string, e.g., '106D485D0647343F3C316E3965'

    Returns:
        Decoded plain-text password.
    """
    # Translation table used by Cisco Type 7
    xlat = [
        0x64, 0x73, 0x66, 0x64, 0x3B, 0x6B, 0x66, 0x6F,
        0x41, 0x2C, 0x2E, 0x69, 0x79, 0x65, 0x77, 0x72,
        0x6B, 0x6C, 0x64, 0x4A, 0x4B, 0x44, 0x48, 0x53,
        0x55, 0x42
    ]

    # Basic validation
    encoded = encoded.strip()
    if len(encoded) < 4 or not encoded[:2].isdigit():
        raise ValueError("Invalid Type 7 string: must start with two digits (seed).")

    try:
        seed = int(encoded[:2])
    except ValueError:
        raise ValueError("Invalid seed; first two characters must be digits.")

    # Decode hex pairs after the seed
    result_chars = []
    for i in range(2, len(encoded), 2):
        hex_pair = encoded[i:i+2]
        if len(hex_pair) != 2:
            raise ValueError("Invalid length: hex bytes must be in pairs.")
        byte_val = int(hex_pair, 16)
        result_chars.append(chr(byte_val ^ xlat[seed % len(xlat)]))
        seed += 1

    return "".join(result_chars)


if __name__ == "__main__":
    try:
        enc = input("Enter Cisco Type 7 encrypted password: ").strip()
        plain = cisco_type7_decode(enc)
        print(f"Decoded password: \033[1;31m{plain}\033[0m")
    except Exception as e:
        print(f"Error: {e}")
