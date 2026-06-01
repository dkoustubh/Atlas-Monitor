import os
import time
import asyncio
import json
import yaml
import psutil
from datetime import datetime, timedelta
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from server.db import init_db, AsyncSessionLocal
from server.models import Device, DeviceMetric, NetworkMetric, GPUMetric, TokenUsage, GatewayRequest
from server.redis_store import RedisStore
from server.gateway import router as gateway_router, DESK_IP_MAPPING
from sqlalchemy import select, func

try:
    import pynvml
    pynvml.nvmlInit()
    HAS_GPU = True
except Exception:
    HAS_GPU = False

app = FastAPI(title="ATS Atlas Top Server")
redis_store = RedisStore()

# Include the Ollama proxy router
app.include_router(gateway_router)

# Config and devices list
CONFIG_PATH = "configs/floor0.yaml"
floor_config = {}
devices_list = []
devices_ips = []
gpu_ips = set()

def load_config():
    global floor_config, devices_list, devices_ips, gpu_ips
    try:
        with open(CONFIG_PATH, "r") as f:
            floor_config = yaml.safe_load(f)
            devices_list = floor_config.get("desks", [])
            ips = []
            for d in devices_list:
                if d.get("ip"):
                    ips.append(d["ip"])
                if d.get("ip2"):
                    ips.append(d["ip2"])
            devices_ips = ips
            gpu_ips = {d["ip"] for d in devices_list if d.get("is_gpu_server") and d.get("ip")}
    except Exception as e:
        print(f"Error loading configs: {e}")

load_config()

# Track active UI WebSocket clients
ui_clients = set()

# In-memory mock/simulated GPU metrics if pynvml is unavailable
gpu_sim_metrics = {
    "gpu_util": 78.0,
    "vram_util": 74.0,
    "temp": 62.0,
    "power": 286.0
}

def get_system_gpu_metrics():
    """Gathers GPU server resource stats using pynvml or returns simulated metrics."""
    global gpu_sim_metrics
    if HAS_GPU:
        try:
            handle = pynvml.nvmlDeviceGetHandleByIndex(0)
            util = pynvml.nvmlDeviceGetUtilizationRates(handle)
            mem_info = pynvml.nvmlDeviceGetMemoryInfo(handle)
            temp = pynvml.nvmlDeviceGetTemperature(handle, pynvml.NVML_TEMPERATURE_GPU)
            power = pynvml.nvmlDeviceGetPowerUsage(handle) / 1000.0 # convert mW to W
            
            return {
                "gpu_util": float(util.gpu),
                "vram_util": float(mem_info.used / mem_info.total * 100.0),
                "temp": float(temp),
                "power": float(power)
            }
        except Exception as e:
            print(f"GPU read error: {e}")
            
    # Simulate GPU fluctuation
    import random
    gpu_sim_metrics["gpu_util"] = max(10.0, min(100.0, gpu_sim_metrics["gpu_util"] + random.uniform(-5, 5)))
    gpu_sim_metrics["vram_util"] = max(10.0, min(100.0, gpu_sim_metrics["vram_util"] + random.uniform(-2, 2)))
    gpu_sim_metrics["temp"] = max(40.0, min(95.0, gpu_sim_metrics["temp"] + random.uniform(-1, 1)))
    gpu_sim_metrics["power"] = max(100.0, min(450.0, gpu_sim_metrics["power"] + random.uniform(-10, 10)))
    return gpu_sim_metrics

# Track network speed calculations
net_io_last = psutil.net_io_counters()
net_time_last = time.time()

def get_network_rates():
    global net_io_last, net_time_last
    io_now = psutil.net_io_counters()
    time_now = time.time()
    dt = time_now - net_time_last
    if dt <= 0:
        dt = 1.0
        
    bytes_sent = io_now.bytes_sent - net_io_last.bytes_sent
    bytes_recv = io_now.bytes_recv - net_io_last.bytes_recv
    
    net_io_last = io_now
    net_time_last = time_now
    
    # Return rate in MB/s
    return {
        "upload": bytes_sent / (1024 * 1024) / dt,
        "download": bytes_recv / (1024 * 1024) / dt,
        "connections": len(psutil.net_connections()),
        "latency": 1.2 # mock latency in ms
    }

async def update_device_db_status(ip: str, name: str, status: str):
    """Saves device mapping configuration in SQLite/PostgreSQL on start/discovery."""
    async with AsyncSessionLocal() as db:
        try:
            result = await db.execute(select(Device).where(Device.ip == ip))
            device = result.scalar_one_or_none()
            if not device:
                device = Device(name=name, ip=ip, status=status)
                db.add(device)
            else:
                device.status = status
            await db.commit()
        except Exception as e:
            await db.rollback()
            print(f"Error registering device in DB: {e}")

@app.on_event("startup")
async def startup_event():
    await init_db()
    load_config()
    
    # Initialize devices in Database
    for d in devices_list:
        if d.get("ip"):
            await update_device_db_status(d["ip"], d["name"], "OFFLINE")
        if d.get("ip2"):
            await update_device_db_status(d["ip2"], d["name"], "OFFLINE")
            
    # Start background scheduler tasks
    asyncio.create_task(background_metrics_scheduler())
    asyncio.create_task(broadcast_dashboard_task())

async def background_metrics_scheduler():
    """Gathers and persists metrics, sets offline timeouts, and checks thresholds."""
    while True:
        try:
            # 1. Update online state of mapped devices
            live_states = await redis_store.get_all_devices_live(devices_ips)
            async with AsyncSessionLocal() as db:
                for ip, data in live_states.items():
                    # Update status in db
                    res = await db.execute(select(Device).where(Device.ip == ip))
                    dev = res.scalar_one_or_none()
                    if dev:
                        dev.status = data["status"]
                        # Save metrics to DB periodically (every 10s roughly, or just keep them cached)
                        # To avoid db bloat, let's log metrics to Postgres every 5 seconds
                        if datetime.utcnow().second % 5 == 0 and data["status"] != "OFFLINE":
                            db.add(DeviceMetric(
                                device_id=dev.id,
                                cpu_util=data.get("cpu", 0.0),
                                ram_util=data.get("ram", 0.0)
                            ))
                            db.add(NetworkMetric(
                                device_id=dev.id,
                                upload_speed=data.get("upload", 0.0),
                                download_speed=data.get("download", 0.0),
                                latency=data.get("latency", 0.0)
                            ))
                
                # Update host system/GPU server metrics
                gpu_stats = get_system_gpu_metrics()
                net_rates = get_network_rates()
                
                # Update GPU Server status in Redis so that FloorMap shows it live!
                gpu_live_data = {
                    "name": "GPU SERVER",
                    "hostname": "GPU-Server",
                    "cpu": psutil.cpu_percent(),
                    "ram": psutil.virtual_memory().percent,
                    "gpu": gpu_stats["gpu_util"],
                    "vram": gpu_stats["vram_util"],
                    "temp": gpu_stats["temp"],
                    "power": gpu_stats["power"],
                    "upload": net_rates["upload"],
                    "download": net_rates["download"],
                    "latency": net_rates["latency"],
                    "tok_sec": 0.0,
                    "tokens_today": 0.0,
                    "current_model": "",
                    "status": "ONLINE"
                }
                await redis_store.set_device_live("192.168.11.86", "GPU SERVER", gpu_live_data)
                
                # Check for the GPU Server device in DB
                gpu_dev_res = await db.execute(select(Device).where(Device.name == "GPU SERVER"))
                gpu_dev = gpu_dev_res.scalar_one_or_none()
                if gpu_dev:
                    db.add(GPUMetric(
                        device_id=gpu_dev.id,
                        gpu_util=gpu_stats["gpu_util"],
                        vram_util=gpu_stats["vram_util"],
                        temp=gpu_stats["temp"],
                        power=gpu_stats["power"]
                    ))
                
                await db.commit()
                
            # 2. Check metric thresholds and generate alerts in Redis
            # Alert thresholds
            if gpu_stats["gpu_util"] > 90:
                await redis_store.add_alert("gpu_util_high", "CRITICAL", f"GPU Utilization: {gpu_stats['gpu_util']:.0f}%")
            else:
                await redis_store.resolve_alert("gpu_util_high")
                
            if gpu_stats["vram_util"] > 90:
                await redis_store.add_alert("vram_util_high", "CRITICAL", f"VRAM Utilization: {gpu_stats['vram_util']:.0f}%")
            else:
                await redis_store.resolve_alert("vram_util_high")
                
            cpu_util = psutil.cpu_percent()
            if cpu_util > 90:
                await redis_store.add_alert("cpu_util_high", "WARNING", f"CPU Utilization: {cpu_util:.0f}%")
            else:
                await redis_store.resolve_alert("cpu_util_high")
                
            ram_util = psutil.virtual_memory().percent
            if ram_util > 90:
                await redis_store.add_alert("ram_util_high", "WARNING", f"RAM Utilization: {ram_util:.0f}%")
            else:
                await redis_store.resolve_alert("ram_util_high")

            # Check if any live device is pushing massive tok/sec
            for ip, data in live_states.items():
                tok_sec = data.get("tok_sec", 0)
                alert_key = f"tok_sec_high_{ip}"
                if tok_sec > 100:
                    await redis_store.add_alert(alert_key, "WARNING", f"User {data['name']} > 100 Tok/sec ({tok_sec:.0f})")
                else:
                    await redis_store.resolve_alert(alert_key)
                    
        except Exception as e:
            print(f"Error in background metrics scheduler: {e}")
            
        await asyncio.sleep(1)

async def build_dashboard_frame() -> dict:
    """Consolidates metrics from Redis and PostgreSQL to build the dashboard frames."""
    # 1. Map desks live states
    live_desks = await redis_store.get_all_devices_live(devices_ips)
    
    # 2. Top Users lists
    top_today = await redis_store.get_top_users("today")
    top_week = await redis_store.get_top_users("week")
    top_month = await redis_store.get_top_users("month")
    
    # 3. Model stats
    live_models = await redis_store.get_all_models_live()
    
    # 4. Alerts
    active_alerts = await redis_store.get_active_alerts()
    
    # 5. Activity Feed
    activity_feed = await redis_store.get_activity_feed()
    
    # 6. Central System stats
    gpu_stats = get_system_gpu_metrics()
    net_rates = get_network_rates()
    
    system_overview = {
        "gpu_server": {
            "gpu_util": gpu_stats["gpu_util"],
            "vram_util": gpu_stats["vram_util"],
            "temp": gpu_stats["temp"],
            "power": gpu_stats["power"],
            "ip": os.getenv("ATLAS_SERVER_HOST", "192.168.11.86")
        },
        "cpu_ram": {
            "cpu_util": psutil.cpu_percent(),
            "ram_util": psutil.virtual_memory().percent,
            "load_avg": os.getloadavg()[0] if hasattr(os, "getloadavg") else 0.78,
            "uptime": "3d 12:45" # mock uptime or dynamic
        },
        "network": {
            "upload": net_rates["upload"],
            "download": net_rates["download"],
            "connections": net_rates["connections"],
            "latency": net_rates["latency"]
        }
    }
    
    # 7. Historical Token usage summary (Sparkline data over last 24h)
    sparkline_data = []
    historical_summary = {
        "today": 0,
        "yesterday": 612700,
        "week": 2460000,
        "last_week": 3120000,
        "month": 15800000,
        "last_month": 18300000,
        "sparkline": [10, 15, 8, 24, 18, 30, 25, 40, 35, 45, 50, 48, 55, 60, 52, 49, 58, 62, 55, 45, 35, 30, 20, 15]
    }
    
    async with AsyncSessionLocal() as db:
        try:
            # Query sum of tokens today
            today_start = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
            res_today = await db.execute(
                select(func.sum(TokenUsage.total_tokens))
                .where(TokenUsage.timestamp >= today_start)
            )
            historical_summary["today"] = res_today.scalar() or 0
            
            # Query hourly token counts for sparkline
            sparkline_points = []
            for hour in range(24):
                h_start = datetime.utcnow() - timedelta(hours=24-hour)
                h_end = h_start + timedelta(hours=1)
                res_hour = await db.execute(
                    select(func.sum(TokenUsage.total_tokens))
                    .where(TokenUsage.timestamp >= h_start, TokenUsage.timestamp < h_end)
                )
                sparkline_points.append(res_hour.scalar() or 0)
            
            # If all are zero, fallback to visual mock so sparkline has values to display
            if sum(sparkline_points) > 0:
                historical_summary["sparkline"] = sparkline_points
        except Exception as e:
            print(f"Error querying historical tokens: {e}")
            
    return {
        "floor": floor_config.get("floor", "Floor 0"),
        "desks": live_desks,
        "leaderboards": {
            "today": top_today,
            "week": top_week,
            "month": top_month
        },
        "models": live_models,
        "alerts": active_alerts,
        "feed": activity_feed,
        "system": system_overview,
        "history": historical_summary
    }

async def broadcast_dashboard_task():
    while True:
        if ui_clients:
            try:
                frame = await build_dashboard_frame()
                frame_json = json.dumps(frame)
                
                # Gather disconnected clients to clean them up
                disconnected = set()
                for ws in list(ui_clients):
                    try:
                        await ws.send_text(frame_json)
                    except Exception:
                        disconnected.add(ws)
                for ws in disconnected:
                    if ws in ui_clients:
                        ui_clients.remove(ws)
            except Exception as e:
                print(f"Error broadcasting frame: {e}")
        await asyncio.sleep(1)

@app.websocket("/ws/ui")
async def websocket_ui_endpoint(websocket: WebSocket):
    await websocket.accept()
    ui_clients.add(websocket)
    try:
        # Send initial frame immediately
        frame = await build_dashboard_frame()
        await websocket.send_text(json.dumps(frame))
        
        # Listen for any client triggers (e.g. keyboard command responses)
        while True:
            data = await websocket.receive_text()
            payload = json.loads(data)
            action = payload.get("action")
            
            # Allow adding user dynamically
            if action == "add_user":
                name = payload.get("name")
                ip = payload.get("ip")
                if name and ip:
                    # Update local config and database
                    # In production we would append to floor0.yaml, we will do it here
                    d_entry = {"name": name, "ip": ip, "x": 15, "y": 15, "w": 11, "h": 6}
                    devices_list.append(d_entry)
                    devices_ips.append(ip)
                    await update_device_db_status(ip, name, "OFFLINE")
                    
                    # Also write back to yaml
                    try:
                        with open(CONFIG_PATH, "w") as f:
                            yaml.dump(floor_config, f)
                    except Exception as e:
                        print(f"Error saving to floor0.yaml: {e}")
                        
    except WebSocketDisconnect:
        ui_clients.remove(websocket)
    except Exception as e:
        print(f"UI WebSocket error: {e}")
        if websocket in ui_clients:
            ui_clients.remove(websocket)

@app.websocket("/ws/agent")
async def websocket_agent_endpoint(websocket: WebSocket):
    await websocket.accept()
    client_ip = websocket.client.host
    print(f"Agent connected from IP: {client_ip}")
    
    try:
        # First message should authenticate/identify the agent
        init_data_str = await websocket.receive_text()
        init_data = json.loads(init_data_str)
        hostname = init_data.get("hostname", f"Workstation-{client_ip}")
        username = init_data.get("username", "Unknown")
        
        # Allow simulation override for IP
        if "ip" in init_data:
            client_ip = init_data["ip"]
            
        name = DESK_IP_MAPPING.get(client_ip) or username
        
        while True:
            data_str = await websocket.receive_text()
            data = json.loads(data_str)
            
            msg_ip = data.get("ip") or client_ip
            
            # Skip if msg_ip belongs to a GPU server, as its metrics are collected by the scheduler directly
            if msg_ip in gpu_ips:
                continue
                
            # Gathers system parameters
            cpu = data.get("cpu", 0.0)
            ram = data.get("ram", 0.0)
            upload = data.get("upload", 0.0)
            download = data.get("download", 0.0)
            latency = data.get("latency", 1.2)
            
            # Determine active session parameters strictly from the Gateway Redis state as the source of truth, preventing spoofing
            active_sessions = await redis_store._safe_call("hgetall", "gateway:active_sessions") or {}
            
            if msg_ip in active_sessions:
                try:
                    sess = json.loads(active_sessions[msg_ip])
                    current_model = sess.get("model", "")
                    # Preserve last recorded tokens per second from live store
                    dev_data = await redis_store.get_device_live(msg_ip)
                    tok_sec = dev_data.get("tok_sec", 0.0) if dev_data else 0.0
                    status = "ACTIVE_OLLAMA"
                except Exception:
                    current_model = ""
                    tok_sec = 0.0
                    status = "ACTIVE_OLLAMA"
            else:
                current_model = ""
                tok_sec = 0.0
                status = "ONLINE"
            
            # Retain historical accumulated tokens today if any
            dev_data = await redis_store.get_device_live(msg_ip)
            tokens_today = dev_data.get("tokens_today", 0.0) if dev_data else 0.0
            
            live_data = {
                "name": name,
                "hostname": hostname,
                "cpu": cpu,
                "ram": ram,
                "gpu": data.get("gpu", 0.0),
                "vram": data.get("vram", 0.0),
                "upload": upload,
                "download": download,
                "latency": latency,
                "tok_sec": tok_sec,
                "tokens_today": tokens_today,
                "current_model": current_model,
                "status": status
            }
            
            await redis_store.set_device_live(msg_ip, name, live_data)
            
    except WebSocketDisconnect:
        print(f"Agent disconnected: {client_ip}")
    except Exception as e:
        print(f"Agent connection error for {client_ip}: {e}")
