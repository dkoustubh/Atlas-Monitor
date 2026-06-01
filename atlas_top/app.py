import os
import json
import asyncio
import yaml
import websockets
from datetime import datetime
from rich.panel import Panel
from rich.text import Text
from rich.table import Table
from rich.console import RenderableType

from textual.app import App, ComposeResult
from textual.containers import Container, Horizontal, Vertical, Grid
from textual.widgets import Header, Footer, Static, Label, Input, Button, DataTable
from textual.reactive import reactive
from textual.screen import ModalScreen
from textual.binding import Binding

CSS_CONTENT = """
Screen {
    background: #050505;
    color: #e0e0e0;
}

#main-container {
    height: 100%;
}

#left-panel {
    width: 76%;
    height: 100%;
}

#right-panel {
    width: 24%;
    height: 100%;
    border-left: solid #222;
    padding-left: 1;
}

FloorMap {
    height: 60%;
    border: double #00ff00;
    background: #050505;
    overflow: auto auto;
}

#system-overview {
    height: 18%;
    border: tall #00aaff;
    background: #08080c;
}

#bottom-row {
    height: 22%;
}

#model-usage-panel {
    width: 35%;
    border: tall #ff55ff;
    height: 100%;
}

#selected-user-panel {
    width: 35%;
    border: tall #ffff55;
    height: 100%;
}

#historical-panel {
    width: 30%;
    border: tall #00ff00;
    height: 100%;
}

DeskCard {
    position: absolute;
    border: solid #333333;
    background: #111111;
    padding: 0 1;
}

DeskCard.online {
    border: solid #00aaff;
    background: #001122;
}

DeskCard.idle {
    border: solid #555555;
    background: #111111;
}

DeskCard.offline {
    border: solid #ff0000;
    background: #1a0505;
}

DeskCard.gpu_server {
    border: double #00ffff;
    background: #001a1a;
}

DeskCard.active_ollama {
    border: double #00ff00;
    background: #002200;
}

DeskCard:focus {
    border: double #ffffff;
    background: #222222;
}

#modal_container {
    padding: 1 2;
    background: #161616;
    border: tall #00ff00;
    width: 50;
    height: 22;
    align: center middle;
}

#modal_container Label {
    margin-bottom: 1;
    color: #00ff00;
}

#modal_container Input {
    margin-bottom: 1;
    border: solid #333;
    background: #000;
}

#modal_container Horizontal {
    align: right middle;
    margin-top: 1;
}

#modal_container Button {
    margin-left: 2;
}
"""

def make_char_bar(value: float, max_blocks: int = 10) -> Text:
    """Return a Rich Text object with colored progress bar according to the spec:
    0-50% Green, 50-80% Yellow, 80-100% Red.
    """
    val = float(value)
    filled = int(round((val / 100.0) * max_blocks))
    filled = max(0, min(max_blocks, filled))
    empty = max_blocks - filled
    
    # Determine the color strictly based on the value
    if val <= 50.0:
        color = "green"
    elif val <= 80.0:
        color = "yellow"
    else:
        color = "red"
        
    bar = Text()
    for _ in range(filled):
        bar.append("█", style=color)
    for _ in range(empty):
        bar.append("░", style="#262626")
    return bar

class Sparkline:
    def __init__(self, values: list, width: int = None):
        self.values = values
        self.width = width

    def __rich__(self) -> Text:
        if not self.values:
            return Text("")
        
        bars = " ▂▃▄▅▆▇█"
        vals = list(self.values)
        
        if self.width and len(vals) > self.width:
            step = len(vals) / self.width
            vals = [vals[int(i * step)] for i in range(self.width)]
        
        min_v = min(vals)
        max_v = max(vals)
        range_v = max_v - min_v
        
        spark = ""
        for v in vals:
            if range_v == 0:
                idx = 0
            else:
                idx = int(((v - min_v) / range_v) * 7)
                idx = max(0, min(7, idx))
            spark += bars[idx]
            
        return Text(spark, style="green")

class DeskCard(Static):
    can_focus = True
    
    def __init__(self, desk_info: dict, **kwargs):
        super().__init__(**kwargs)
        self.desk_info = desk_info
        self.metrics = {
            "status": "OFFLINE",
            "cpu": 0.0,
            "gpu": 0.0,
            "ram": 0.0,
            "tok_sec": 0.0,
            "tokens_today": 0.0
        }
        self.metrics2 = {
            "status": "OFFLINE",
            "cpu": 0.0,
            "gpu": 0.0,
            "ram": 0.0,
            "tok_sec": 0.0,
            "tokens_today": 0.0
        }
        
    def update_metrics(self, data: dict):
        if self.desk_info.get("is_merged") and data.get("ip") == self.desk_info.get("ip2"):
            self.metrics2.update(data)
        else:
            self.metrics.update(data)
            
        self.remove_class("online")
        self.remove_class("idle")
        self.remove_class("offline")
        self.remove_class("gpu_server")
        self.remove_class("active_ollama")
        
        status1 = self.metrics.get("status", "OFFLINE")
        status2 = self.metrics2.get("status", "OFFLINE") if self.desk_info.get("is_merged") else "OFFLINE"
        
        if self.desk_info.get("is_gpu_server"):
            self.add_class("gpu_server")
        elif "ACTIVE_OLLAMA" in [status1, status2]:
            self.add_class("active_ollama")
        elif "ONLINE" in [status1, status2]:
            self.add_class("online")
        elif "IDLE" in [status1, status2]:
            self.add_class("idle")
        else:
            self.add_class("offline")
            
        self.refresh()

    def render(self) -> RenderableType:
        if self.desk_info.get("is_merged"):
            name = self.desk_info["name"]
            status1 = self.metrics.get("status", "OFFLINE")
            status2 = self.metrics2.get("status", "OFFLINE")
            
            text = Text()
            text.append(f"● {name}\n", style="bold white")
            
            # --- Machine 1: PC ---
            status_str1 = "🟢 ACTIVE" if status1 == "ACTIVE_OLLAMA" else "🔵 ONLINE" if status1 == "ONLINE" else "⚪ IDLE" if status1 == "IDLE" else "🔴 OFFLINE"
            text.append("PC  ", style="bold white")
            text.append(status_str1 + "\n", style="bold green" if status1 == "ACTIVE_OLLAMA" else "bold blue" if status1 == "ONLINE" else "bold red" if status1 == "OFFLINE" else "bold yellow")
            
            if status1 != "OFFLINE":
                cpu1 = self.metrics.get("cpu", 0.0)
                ram1 = self.metrics.get("ram", 0.0)
                text.append(f"C:{cpu1:2.0f}% R:{ram1:2.0f}% ", style="dim cyan")
                
                tok_sec1 = self.metrics.get("tok_sec", 0.0)
                tok_today1 = self.metrics.get("tokens_today", 0)
                k_val1 = tok_today1 / 1000.0
                if tok_sec1 > 0:
                    text.append(f"{tok_sec1:.0f}t/s\n", style="bold green")
                else:
                    text.append(f"Tdy:{k_val1:.1f}k\n", style="dim")
            else:
                tok_today1 = self.metrics.get("tokens_today", 0)
                k_val1 = tok_today1 / 1000.0
                text.append(f"Today: {k_val1:.1f}k\n", style="dim")
            
            # --- Divider ---
            text.append("──────────────\n", style="dim")
            
            # --- Machine 2: Mac ---
            status_str2 = "🟢 ACTIVE" if status2 == "ACTIVE_OLLAMA" else "🔵 ONLINE" if status2 == "ONLINE" else "⚪ IDLE" if status2 == "IDLE" else "🔴 OFFLINE"
            text.append("Mac ", style="bold white")
            text.append(status_str2 + "\n", style="bold green" if status2 == "ACTIVE_OLLAMA" else "bold blue" if status2 == "ONLINE" else "bold red" if status2 == "OFFLINE" else "bold yellow")
            
            if status2 != "OFFLINE":
                cpu2 = self.metrics2.get("cpu", 0.0)
                ram2 = self.metrics2.get("ram", 0.0)
                text.append(f"C:{cpu2:2.0f}% R:{ram2:2.0f}% ", style="dim cyan")
                
                tok_sec2 = self.metrics2.get("tok_sec", 0.0)
                tok_today2 = self.metrics2.get("tokens_today", 0)
                k_val2 = tok_today2 / 1000.0
                if tok_sec2 > 0:
                    text.append(f"{tok_sec2:.0f}t/s\n", style="bold green")
                else:
                    text.append(f"Tdy:{k_val2:.1f}k\n", style="dim")
            else:
                tok_today2 = self.metrics2.get("tokens_today", 0)
                k_val2 = tok_today2 / 1000.0
                text.append(f"Today: {k_val2:.1f}k\n", style="dim")
                
            return text

        name = self.desk_info["name"]
        ip = self.desk_info.get("ip") or "OFFLINE"
        status = self.metrics.get("status", "OFFLINE")
        
        text = Text()
        if status == "ONLINE":
            status_str = "🔵 ONLINE"
        elif status == "IDLE":
            status_str = "⚪ IDLE"
        elif status == "ACTIVE_OLLAMA":
            status_str = "🟢 ACTIVE"
        elif self.desk_info.get("is_gpu_server"):
            status_str = "🔵 RUNNING"
        else:
            status_str = "🔴 OFFLINE"
            
        text.append(f"● {name}\n", style="bold white")
        text.append(f"{ip}\n", style="dim cyan")
        
        status_style = "bold green" if status == "ACTIVE_OLLAMA" else "bold blue" if status in ["ONLINE", "GPU_SERVER"] else "bold red" if status == "OFFLINE" else "bold yellow"
        text.append(f"{status_str}\n", style=status_style)
        
        if status != "OFFLINE" or self.desk_info.get("is_gpu_server"):
            cpu_val = self.metrics.get("cpu", 0.0)
            ram_val = self.metrics.get("ram", 0.0)
            
            if self.desk_info.get("is_gpu_server"):
                gpu_val = self.metrics.get("gpu", 0.0)
                vram_val = self.metrics.get("vram", 0.0)
                text.append("GPU "); text.append(make_char_bar(gpu_val, 7)); text.append(f" {gpu_val:.0f}%\n", style="white")
                text.append("VRM "); text.append(make_char_bar(vram_val, 7)); text.append(f" {vram_val:.0f}%\n", style="white")
                text.append("CPU "); text.append(make_char_bar(cpu_val, 7)); text.append(f" {cpu_val:.0f}%\n", style="white")
                text.append("RAM "); text.append(make_char_bar(ram_val, 7)); text.append(f" {ram_val:.0f}%\n", style="white")
                
                temp = self.metrics.get("temp", 0.0)
                power = self.metrics.get("power", 0.0)
                if temp > 0 or power > 0:
                    text.append(f"T:{temp:.0f}°C | P:{power:.0f}W\n", style="dim")
                else:
                    text.append("System server node\n", style="dim")
            else:
                text.append("CPU "); text.append(make_char_bar(cpu_val, 7)); text.append(f" {cpu_val:.0f}%\n", style="white")
                text.append("RAM "); text.append(make_char_bar(ram_val, 7)); text.append(f" {ram_val:.0f}%\n", style="white")
                
                current_model = self.metrics.get("current_model", "")
                if current_model:
                    if len(current_model) > 14:
                        display_model = current_model[:11] + "..."
                    else:
                        display_model = current_model
                    text.append(f"Model: {display_model}\n", style="cyan")
                else:
                    text.append("Model: None\n", style="dim")
                    
                tok_sec = self.metrics.get("tok_sec", 0.0)
                tok_today = self.metrics.get("tokens_today", 0)
                k_val = tok_today / 1000.0
                
                if tok_sec > 0:
                    text.append(f"{tok_sec:.0f} t/s | Today:{k_val:.1f}k\n", style="bold green")
                else:
                    text.append(f"Today: {k_val:.1f}k\n", style="dim")
        else:
            text.append("\n\n")
            current_model = self.metrics.get("current_model", "")
            if current_model:
                if len(current_model) > 14:
                    display_model = current_model[:11] + "..."
                else:
                    display_model = current_model
                text.append(f"Model: {display_model}\n", style="cyan")
            else:
                text.append("Model: None\n", style="dim")
                
            tok_today = self.metrics.get("tokens_today", 0)
            k_val = tok_today / 1000.0
            text.append(f"Today: {k_val:.1f}k\n", style="dim")
            
        return text

class FloorMap(Static):
    def __init__(self, desks: list, **kwargs):
        super().__init__(**kwargs)
        self.desks = desks
        self.cards = {}
        
    def compose(self) -> ComposeResult:
        for idx, d in enumerate(self.desks):
            card = DeskCard(d, id=f"card-{d['name'].replace(' ', '_')}-{idx}")
            card.styles.offset = (d["x"], d["y"])
            card.styles.width = d["w"]
            card.styles.height = d["h"]
            self.cards[d["ip"] or d["name"]] = card
            if d.get("ip2"):
                self.cards[d["ip2"]] = card
            yield card

class AddUserScreen(ModalScreen[tuple]):
    def compose(self) -> ComposeResult:
        yield Vertical(
            Label("Add New Monitor Node / User", style="bold green"),
            Label("Name:"),
            Input(placeholder="e.g. Rushikesh", id="user_name"),
            Label("IP Address:"),
            Input(placeholder="e.g. 192.168.11.16", id="user_ip"),
            Horizontal(
                Button("Save", variant="primary", id="save_btn"),
                Button("Cancel", variant="error", id="cancel_btn")
            ),
            id="modal_container"
        )
        
    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "save_btn":
            name = self.query_one("#user_name").value
            ip = self.query_one("#user_ip").value
            if name and ip:
                self.dismiss((name, ip))
        else:
            self.dismiss(None)

class AtlasMonitorApp(App):
    TITLE = "Atlas Monitor"
    SUB_TITLE = "Made by: Koustubh"
    CSS = CSS_CONTENT
    BINDINGS = [
        Binding("up,w", "navigate_up", "Navigate Up", show=False),
        Binding("down,s", "navigate_down", "Navigate Down", show=False),
        Binding("left,a", "navigate_left", "Navigate Left", show=False),
        Binding("right,d", "navigate_right", "Navigate Right", show=False),
        Binding("enter", "select_desk", "Enter: Details"),
        Binding("r", "refresh_data", "R: Refresh"),
        Binding("a", "add_user_prompt", "A: Add User"),
        Binding("q", "quit", "Q: Quit")
    ]
    
    selected_desk_ip = reactive("")
    
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        # Load configs
        with open("configs/floor0.yaml", "r") as f:
            self.config = yaml.safe_load(f)
            
        self.desks = self.config.get("desks", [])
        self.selected_index = 0
        self.dashboard_data = {}
        
    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        
        yield Horizontal(
            Vertical(
                FloorMap(self.desks, id="floor-map"),
                Static(id="system-overview"),
                Horizontal(
                    Static(id="model-usage-panel"),
                    Static(id="selected-user-panel"),
                    Static(id="historical-panel"),
                    id="bottom-row"
                ),
                id="left-panel"
            ),
            Vertical(
                Static(id="sidebar-top-users"),
                Static(id="sidebar-alerts"),
                Static(id="sidebar-feed"),
                id="right-panel"
            ),
            id="main-container"
        )
        
        yield Footer()

    async def on_mount(self):
        # Set focus to the first card
        self.focus_desk_card()
        # Launch websocket worker task
        self.run_worker(self.websocket_listener())

    def focus_desk_card(self):
        if self.desks:
            desk = self.desks[self.selected_index]
            self.selected_desk_ip = desk.get("ip") or desk["name"]
            card_id = f"#card-{desk['name'].replace(' ', '_')}-{self.selected_index}"
            try:
                card = self.query_one(card_id)
                card.focus()
            except Exception:
                pass
            self.update_bottom_panels()

    def action_navigate_up(self):
        # Simply move index up
        if self.desks:
            self.selected_index = (self.selected_index - 1) % len(self.desks)
            self.focus_desk_card()

    def action_navigate_down(self):
        if self.desks:
            self.selected_index = (self.selected_index + 1) % len(self.desks)
            self.focus_desk_card()

    def action_navigate_left(self):
        # Navigate left or tab backwards
        self.action_navigate_up()

    def action_navigate_right(self):
        # Navigate right or tab forwards
        self.action_navigate_down()

    async def action_add_user_prompt(self):
        def handle_add_user(result):
            if result:
                name, ip = result
                # Send websocket action to save to DB/YAML on the server
                asyncio.create_task(self.send_server_action("add_user", {"name": name, "ip": ip}))
                # Append locally to show instantly
                self.desks.append({
                    "name": name,
                    "ip": ip,
                    "x": 15,
                    "y": 15,
                    "w": 11,
                    "h": 6
                })
                # Re-compose floormap could be hard, we prompt restart or dynamically add it
                # For safety, let the user reload or let websocket update it
                
        self.push_screen(AddUserScreen(), handle_add_user)

    async def send_server_action(self, action: str, data: dict):
        if hasattr(self, "websocket") and self.websocket:
            try:
                payload = {"action": action}
                payload.update(data)
                await self.websocket.send(json.dumps(payload))
            except Exception:
                pass

    async def websocket_listener(self):
        server_host = os.getenv("ATLAS_SERVER_HOST", "localhost")
        server_port = os.getenv("ATLAS_SERVER_PORT", "8000")
        uri = f"ws://{server_host}:{server_port}/ws/ui"
        while True:
            try:
                async with websockets.connect(uri) as ws:
                    self.websocket = ws
                    while True:
                        msg = await ws.recv()
                        data = json.loads(msg)
                        self.dashboard_data = data
                        
                        try:
                            # Update all desk cards
                            floor_map = self.query_one("#floor-map")
                            for ip_key, card in floor_map.cards.items():
                                desk_data = data["desks"].get(ip_key)
                                if desk_data:
                                    card.update_metrics(desk_data)
                                    
                            # Update other widgets
                            self.update_system_overview()
                            self.update_sidebar()
                            self.update_bottom_panels()
                        except Exception as ex:
                            import traceback
                            with open("client_error.log", "a") as logf:
                                logf.write(f"UI update failed: {ex}\n")
                                traceback.print_exc(file=logf)
                            raise ex
                        
            except Exception as e:
                # Connection error: set all cards to Offline
                floor_map = self.query_one("#floor-map")
                for card in floor_map.cards.values():
                    card.update_metrics({"status": "OFFLINE", "cpu": 0, "ram": 0})
                
                self.query_one("#sidebar-alerts").update(
                    Panel(
                        Text("❌ SERVER DISCONNECTED\nRetrying connection...", style="bold red"),
                        title="ALERTS",
                        border_style="red"
                    )
                )
                await asyncio.sleep(3)

    def update_system_overview(self):
        sys_data = self.dashboard_data.get("system")
        if not sys_data:
            return
            
        gpu_server = sys_data["gpu_server"]
        cpu_ram = sys_data["cpu_ram"]
        net = sys_data["network"]
        
        gpu_bar = make_char_bar(gpu_server["gpu_util"], 10)
        vram_bar = make_char_bar(gpu_server["vram_util"], 10)
        cpu_bar = make_char_bar(cpu_ram["cpu_util"], 10)
        ram_bar = make_char_bar(cpu_ram["ram_util"], 10)
        
        content = Table.grid(expand=True)
        content.add_column(ratio=1)
        content.add_column(ratio=1)
        content.add_column(ratio=1)
        
        col1 = Text()
        gpu_ip = gpu_server.get("ip", "192.168.11.86")
        col1.append(f"GPU SERVER ({gpu_ip})\n", style="bold cyan")
        col1.append(f"GPU Utilization  {gpu_server['gpu_util']:.0f}%  "); col1.append(gpu_bar); col1.append("\n")
        col1.append(f"VRAM Utilization {gpu_server['vram_util']:.0f}%  "); col1.append(vram_bar); col1.append("\n")
        col1.append(f"GPU Temperature  "); col1.append(f"{gpu_server['temp']:.0f}°C", style="green"); col1.append("\n")
        col1.append(f"Power Draw       "); col1.append(f"{gpu_server['power']:.0f}W", style="yellow")
        
        col2 = Text()
        col2.append("CPU & RAM\n", style="bold cyan")
        col2.append(f"CPU Utilization  {cpu_ram['cpu_util']:.0f}%  "); col2.append(cpu_bar); col2.append("\n")
        col2.append(f"RAM Utilization  {cpu_ram['ram_util']:.0f}%  "); col2.append(ram_bar); col2.append("\n")
        col2.append(f"Load Average     {cpu_ram['load_avg']:.2f}\n")
        col2.append(f"Uptime           {cpu_ram['uptime']}")
        
        col3 = Text()
        col3.append("NETWORK OVERVIEW\n", style="bold cyan")
        col3.append(f"Upload Speed     "); col3.append(f"{net['upload']:.1f} MB/s", style="green"); col3.append("\n")
        col3.append(f"Download Speed   "); col3.append(f"{net['download']:.1f} MB/s", style="green"); col3.append("\n")
        col3.append(f"Total Connections {net['connections']}\n")
        col3.append(f"Latency          "); col3.append(f"{net['latency']:.1f} ms", style="cyan")
        
        content.add_row(col1, col2, col3)
        self.query_one("#system-overview").update(
            Panel(content, title="SYSTEM OVERVIEW", border_style="blue")
        )

    def update_sidebar(self):
        # 1. Top Users Today
        leaders = self.dashboard_data.get("leaderboards", {})
        today_list = leaders.get("today", [])
        
        top_text = Text()
        top_text.append("TOP USERS TODAY\n", style="bold cyan")
        for i, user in enumerate(today_list[:5]):
            tokens_k = user["tokens"] / 1000.0
            top_text.append(f"{i+1}. {user['name']:<15} ")
            top_text.append(f"{tokens_k:.1f}k\n", style="green")
            
        top_text.append("\nTOP USERS THIS WEEK\n", style="bold cyan")
        for i, user in enumerate(leaders.get("week", [])[:5]):
            tokens_k = user["tokens"] / 1000.0
            top_text.append(f"{i+1}. {user['name']:<15} ")
            top_text.append(f"{tokens_k:.1f}k\n", style="green")
            
        self.query_one("#sidebar-top-users").update(Panel(top_text, title="LEADERBOARDS"))
        
        # 2. Alerts Panel
        alerts = self.dashboard_data.get("alerts", [])
        alert_text = Text()
        if not alerts:
            alert_text.append("✅ No Critical Alerts", style="bold green")
        else:
            for alert in alerts[:3]:
                sym = "⚠️" if alert["level"] == "WARNING" else "🚨"
                color = "yellow" if alert["level"] == "WARNING" else "red"
                alert_text.append(f"{sym} {alert['message']}\n", style=color)
        self.query_one("#sidebar-alerts").update(Panel(alert_text, title="ALERTS", border_style="yellow" if alerts else "green"))
        
        # 3. Live Activity Feed
        feed = self.dashboard_data.get("feed", [])
        feed_text = Text()
        for f in feed[:5]:
            feed_text.append(f"{f['timestamp']} ", style="dim")
            feed_text.append(f"{f['username']:<11} ", style="white")
            feed_text.append(f"{f['model']} ", style="blue")
            feed_text.append(f"{f['tok_sec']:.0f} t/s\n", style="green")
        self.query_one("#sidebar-feed").update(Panel(feed_text, title="LIVE ACTIVITY FEED"))

    def update_bottom_panels(self):
        # 1. Model Usage table
        models = self.dashboard_data.get("models", [])
        model_table = Table(box=None, expand=True)
        model_table.add_column("Model Name", style="bold blue")
        model_table.add_column("Tokens")
        model_table.add_column("Avg Tok/s")
        model_table.add_column("VRAM")
        
        for m in models[:4]:
            t_val = m.get("tokens", 0)
            k_tokens = f"{t_val / 1000:.1f}k" if t_val >= 1000 else str(t_val)
            model_table.add_row(
                m["model_name"],
                k_tokens,
                f"{m.get('avg_tok_sec', 0.0):.1f} t/s",
                f"{m.get('vram', 15.0):.1f} GB"
            )
        self.query_one("#model-usage-panel").update(Panel(model_table, title="MODEL USAGE TODAY"))
        
        # 2. Selected User Details
        # Find selected desk
        selected_name = "NONE"
        selected_ip = "127.0.0.1"
        
        user_text = Text()
        title_str = "SELECTED USER"
        
        if self.desks:
            desk = self.desks[self.selected_index]
            selected_name = desk["name"]
            selected_ip = desk.get("ip") or "OFFLINE"
            
            if desk.get("is_merged"):
                selected_ip2 = desk.get("ip2")
                tokens1 = 0
                tokens2 = 0
                tok_sec1 = 0.0
                tok_sec2 = 0.0
                model1 = ""
                model2 = ""
                
                if self.dashboard_data:
                    dev_live1 = self.dashboard_data.get("desks", {}).get(selected_ip)
                    dev_live2 = self.dashboard_data.get("desks", {}).get(selected_ip2) if selected_ip2 else None
                    if dev_live1:
                        tokens1 = dev_live1.get("tokens_today", 0)
                        tok_sec1 = dev_live1.get("tok_sec", 0.0)
                        model1 = dev_live1.get("current_model", "")
                    if dev_live2:
                        tokens2 = dev_live2.get("tokens_today", 0)
                        tok_sec2 = dev_live2.get("tok_sec", 0.0)
                        model2 = dev_live2.get("current_model", "")
                
                user_text.append(f"PC Today:  {tokens1/1000:.1f}k tokens | ")
                if tok_sec1 > 0:
                    user_text.append(f"{tok_sec1:.0f} t/s\n", style="bold green")
                else:
                    user_text.append("Idle\n", style="dim")
                if model1:
                    user_text.append(f"  Model: {model1}\n", style="cyan")
                    
                user_text.append(f"Mac Today: {tokens2/1000:.1f}k tokens | ")
                if tok_sec2 > 0:
                    user_text.append(f"{tok_sec2:.0f} t/s\n", style="bold green")
                else:
                    user_text.append("Idle\n", style="dim")
                if model2:
                    user_text.append(f"  Model: {model2}\n", style="cyan")
                    
                title_str = f"{selected_name.upper()} DESK"
            else:
                selected_tokens = 0
                selected_tok_sec = 0
                selected_model = ""
                
                if self.dashboard_data:
                    dev_live = self.dashboard_data.get("desks", {}).get(selected_ip)
                    if dev_live:
                        selected_tokens = dev_live.get("tokens_today", 0)
                        selected_tok_sec = dev_live.get("tok_sec", 0.0)
                        selected_model = dev_live.get("current_model", "")
                
                user_text.append(f"Total Tokens Today:  "); user_text.append(f"{selected_tokens/1000:.1f}k\n", style="green")
                user_text.append(f"Live Tok/sec:        "); user_text.append(f"{selected_tok_sec:.0f}\n\n", style="green")
                user_text.append("MODEL BREAKDOWN\n", style="bold cyan")
                if selected_model:
                    user_text.append(f"{selected_model:<12} ")
                    user_text.append(make_char_bar(50, 8))
                    user_text.append(f" {selected_tok_sec:.0f} t/s\n")
                else:
                    user_text.append("No active sessions", style="dim")
                
                title_str = f"{selected_name.upper()} - {selected_ip}"
            
        self.query_one("#selected-user-panel").update(
            Panel(user_text, title=title_str)
        )
        
        # 3. Historical Summary Panel with Sparkline chart
        history = self.dashboard_data.get("history", {})
        hist_text = Text()
        hist_text.append(f"Today (All Users)  "); hist_text.append(f"{history.get('today', 0)/1000:.1f}k tokens\n", style="green")
        hist_text.append(f"Yesterday          "); hist_text.append(f"{history.get('yesterday', 0)/1000:.1f}k tokens\n", style="dim")
        hist_text.append(f"This Week          "); hist_text.append(f"{history.get('week', 0)/1000000:.2f}M tokens\n", style="dim")
        
        # Generate sparkline if data is available
        spark_vals = history.get("sparkline", [])
        if spark_vals:
            # Scale spark vals for printing
            hist_text.append("\nHourly activity graph:\n")
            spark_str = Sparkline(spark_vals, width=28)
            hist_text.append(spark_str.__rich__())
            hist_text.append("\n24h          18h          12h          6h          Now", style="dim size 8")
            
        self.query_one("#historical-panel").update(Panel(hist_text, title="HISTORICAL SUMMARY"))

    def action_refresh_data(self):
        # Triggers a manual refresh (handled via connection loop normally)
        pass

if __name__ == "__main__":
    app = AtlasMonitorApp()
    app.run()
