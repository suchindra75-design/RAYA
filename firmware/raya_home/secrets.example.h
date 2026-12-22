// Copy of what tools/home_board_setup.py writes to secrets.h. Never put real values in this file.
#pragma once
#define WIFI_NAME     "your Wi-Fi name"
#define WIFI_PASSWORD "your Wi-Fi password"
#define RAYA_SECRET   "made by the setup tool"

// At home: the Mac's name, no encryption, same Wi-Fi.
#define RAYA_HOST     "your-mac.local"
#define RAYA_PORT     8020
#define RAYA_TLS      0

// On a server: its address, port 443, RAYA_TLS 1, and the certificate authority it uses.
#define RAYA_ROOT_CA  ""
