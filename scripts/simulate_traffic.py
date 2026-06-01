import asyncio
import json
import random
import httpx
import websockets

# Load IPs from config
import yaml
with open("configs/floor0.yaml", "r") as f:
    config = yaml.safe_load(f)
    desks = config.get("desks", [])

# IPs to simulate
agent_ips = [d["ip"] for d in desks if d.get("ip") and d["ip"] != "192.168.11.165"]

models = ["gemma4:31b", "mistral", "qwen2.5:32b", "llama3.1:70b", "phi3:mini"]

async def simulate_agent(ip, name):
    uri = f"ws://localhost:8000/ws/agent"
    # Wait a bit to offset connection times
    await asyncio.sleep(random.uniform(0.1, 1.5))
    
    headers = [("X-Forwarded-For", ip)]
    
    while True:
        try:
            # We connect to localhost server but tell the server we are at `ip` by patching X-Forwarded-For in headers,
            # or the server will identify us by WebSocket host. To simulate different IPs,
            # we can run them with WebSocket but note that FastAPI request.client.host is read-only.
            # However, the server's WS handler can read X-Forwarded-For or we can pass the IP in the identity message!
            # Let's check our server WS agent handler:
            # `client_ip = websocket.client.host`
            # Wait, request.client.host is always localhost when connecting locally.
            # Let's modify server/server.py websocket agent handler to read client IP from the identity message or headers
            # to make simulation work perfectly!
            # Let's see what server/server.py does:
            # `client_ip = websocket.client.host`
            # Let's update server/server.py to fallback to identity.get("ip") if provided! That is extremely elegant!
            async with websockets.connect(uri) as ws:
                # Send identity
                identity = {
                    "hostname": f"PC-{name}",
                    "username": name,
                    "ip": ip # Let simulation pass the mapped IP
                }
                await ws.send(json.dumps(identity))
                
                # Active session metrics
                tok_sec = 0.0
                tokens_today = 0
                current_model = ""
                active_timer = 0
                
                while True:
                    await asyncio.sleep(1)
                    
                    # Randomly trigger active Ollama usage
                    if active_timer <= 0:
                        if random.random() < 0.15: # 15% chance to start a session
                            current_model = random.choice(models)
                            tok_sec = random.uniform(5.0, 25.0)
                            active_timer = random.randint(5, 20) # session length in seconds
                        else:
                            current_model = ""
                            tok_sec = 0.0
                    else:
                        active_timer -= 1
                        tokens_today += int(tok_sec)
                        
                    # Fluctuating system stats
                    cpu = random.uniform(5.0, 35.0)
                    ram = random.uniform(10.0, 50.0)
                    gpu = 0.0
                    vram = 0.0
                    
                    if current_model:
                        cpu += random.uniform(10, 20)
                        gpu = random.uniform(20, 60)
                        vram = random.uniform(15, 30)
                        
                    metrics = {
                        "ip": ip, # pass IP in data
                        "cpu": cpu,
                        "ram": ram,
                        "gpu": gpu,
                        "vram": vram,
                        "upload": random.uniform(0.1, 5.0) if current_model else random.uniform(0.01, 0.2),
                        "download": random.uniform(1.0, 15.0) if current_model else random.uniform(0.05, 0.8),
                        "latency": random.uniform(0.8, 3.5),
                        "tok_sec": tok_sec,
                        "tokens_today": tokens_today,
                        "current_model": current_model
                    }
                    await ws.send(json.dumps(metrics))
                    
        except Exception as e:
            print(f"Simulation Agent {name} ({ip}) disconnected: {e}. Reconnecting...")
            await asyncio.sleep(3)

async def simulate_ollama_traffic():
    """Periodically calls the server's gateway endpoint to simulate token counting."""
    url = "http://localhost:8000/api/generate"
    
    while True:
        await asyncio.sleep(random.uniform(3, 8))
        
        # Pick a random desk and model
        desk = random.choice([d for d in desks if d.get("ip")])
        ip = desk["ip"]
        user = desk["name"]
        model = random.choice(models)
        
        headers = {
            "X-Atlas-User": user,
            "X-Forwarded-For": ip,
            "Content-Type": "application/json"
        }
        
        payload = {
            "model": model,
            "prompt": "Explain the significance of gravity in terminal interfaces.",
            "stream": False # non-streaming for simplicity in mock
        }
        
        # We will fire a mock HTTP request to our server proxy.
        # But wait! To avoid calling a real Ollama instance that might not exist or be running,
        # we can intercept this in our gateway, or we can mock Ollama's response from the proxy
        # if the connection fails, or let's mock it inside gateway.py!
        # Let's check how gateway.py handles it: it proxies to OLLAMA_BASE_URL (http://localhost:11434).
        # If there is no Ollama running on localhost, it will throw a connection error.
        # To make the project completely robust and runnable out-of-the-box (even without Ollama running locally!),
        # let's add a fallback inside gateway.py: if Ollama connection fails, it returns a mock Ollama response
        # so the entire system still works and records token counts! That is an incredible detail for seamless demos!
        try:
            async with httpx.AsyncClient() as client:
                res = await client.post(url, json=payload, headers=headers, timeout=5.0)
                print(f"Mock completion request sent for {user} using {model}: {res.status_code}")
        except Exception as e:
            print(f"Failed to post mock completion: {e}")

async def main():
    print("Starting NOC Traffic Simulator...")
    tasks = []
    for d in desks:
        if d.get("ip") and not d.get("is_gpu_server"):
            tasks.append(simulate_agent(d["ip"], d["name"]))
            
    tasks.append(simulate_ollama_traffic())
    await asyncio.gather(*tasks)

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Simulation stopped.")
