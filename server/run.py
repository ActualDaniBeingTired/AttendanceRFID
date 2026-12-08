"""Start the server so the ESP32 can reach it.

Why not "uvicorn main:app"?  That command listens on 127.0.0.1 (this PC only),
so the ESP32 gets "HTTP error: -1". This script listens on 0.0.0.0 (whole network).
"""
import uvicorn
import main

if __name__ == "__main__":
    uvicorn.run(main.app, host="0.0.0.0", port=main.PORT, log_level="warning")
