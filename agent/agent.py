import os
import sys
import time
import socket
import getpass
import json
import asyncio
import psutil
import websockets

SERVER_HOST = os.getenv("ATLAS_SERVER_HOST", "localhost")
SERVER_PORT = os.getenv("ATLAS_SERVER_PORT", "8000")

def get_network_rates(last_io, last_time):
    io_now = psutil.net_io_counters()
    time_now = time.time()
    dt = time_now - last_time
    if dt <= 0:
        dt = 1.0
        
    bytes_sent = io_now.bytes_sent - last_io.bytes_sent
    bytes_recv = io_now.bytes_recv - last_io.bytes_recv
    
    return io_now, time_now, {
        "upload": bytes_sent / (1024 * 1024) / dt,  # MB/s
        "download": bytes_recv / (1024 * 1024) / dt  # MB/s
    }

async def run_agent():
    hostname = socket.gethostname()
    username = getpass.getuser()
    
    uri = f"ws://{SERVER_HOST}:{SERVER_PORT}/ws/agent"
    print(f"Starting ATS Atlas Agent on {hostname} (user: {username})")
    print(f"Connecting to server: {uri}")
    
    net_io_last = psutil.net_io_counters()
    net_time_last = time.time()
    
    while True:
        try:
            async with websockets.connect(uri) as websocket:
                print("Connected to server successfully.")
                
                # Send identity info first
                identity = {
                    "hostname": hostname,
                    "username": username
                }
                await websocket.send(json.dumps(identity))
                
                while True:
                    await asyncio.sleep(1)
                    
                    # Read system stats
                    cpu = psutil.cpu_percent()
                    ram = psutil.virtual_memory().percent
                    net_io_last, net_time_last, rates = get_network_rates(net_io_last, net_time_last)
                    
                    # GPU stats if nvidia-smi is available locally
                    gpu_util = 0.0
                    vram_util = 0.0
                    try:
                        # Optional local check, if GPUS are present on client PC
                        pass
                    except Exception:
                        pass
                    
                    metrics = {
                        "cpu": cpu,
                        "ram": ram,
                        "gpu": gpu_util,
                        "vram": vram_util,
                        "upload": rates["upload"],
                        "download": rates["download"],
                        "latency": 1.2, # default local ping estimation
                        "tok_sec": 0.0,
                        "tokens_today": 0.0,
                        "current_model": ""
                    }
                    
                    await websocket.send(json.dumps(metrics))
                    
        except (websockets.exceptions.ConnectionClosedError, ConnectionRefusedError, socket.gaierror) as e:
            print(f"Connection lost/refused. Retrying in 5 seconds... ({e})")
            await asyncio.sleep(5)
        except Exception as e:
            print(f"Unexpected error: {e}. Reconnecting in 5 seconds...")
            await asyncio.sleep(5)

if __name__ == "__main__":
    try:
        asyncio.run(run_agent())
    except KeyboardInterrupt:
        print("\nAgent stopped by user.")
        sys.exit(0)
