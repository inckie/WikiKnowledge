#!/usr/bin/env python
"""Knowledge Base Manager (kb_manager.py)

:wk-id: kb-manager
:wk-tags: architecture, manager, instances, configuration
:wk-categories: system-architecture

`kb_manager.py` is a UI manager tool included with WikiKnowledge. It allows you to start and stop different instances of WikiKnowledge with their own specific paths and ports, and it provides an interface to view the logs for each instance.

## Configuration (config.json)

The manager relies on a `config.json` file which defines the available knowledge bases, their directory paths, and the ports they should run on.

### Example config.json

Here is an example configuration file outlining multiple instances running on different ports. (Note: Ensure paths match your actual system structure, the paths below are examples.)

```json
{
  "knowledge_bases": {
    "self": {
      "kb_dir": "",
      "port": 8001
    },
    "ProjectAlpha": {
      "kb_dir": "/path/to/project-alpha/knowledge/",
      "port": 8002
    },
    "ToolsDocumentation": {
      "kb_dir": "/path/to/tools/docs/",
      "port": 8003
    },
    "TestingEnv": {
      "kb_dir": "/path/to/tests/knowledge/",
      "port": 8004
    },
    "AgentKnowledge": {
      "kb_dir": "/path/to/agent/knowledge/",
      "port": 8005
    }
  }
}
```

*Note: In the `self` configuration, leaving `kb_dir` empty typically indicates running the current instance's knowledge base.*

## Managing Instances

Using `kb_manager.py`, you can easily launch or terminate instances defined in the `config.json`. The UI manager simplifies the orchestration of multiple WikiKnowledge environments, making it useful for developers working across various projects simultaneously.
"""
import tkinter as tk
from tkinter import ttk
from tkinter import scrolledtext
import json
import subprocess
import threading
import os
import sys
import webbrowser

from kb_tray import TrayIcon, make_icon_image, pystray

CONFIG_FILE = "config.json"

class KBManagerApp:
    def __init__(self, root):
        self.root = root
        self.root.title("Knowledge Base Manager")
        self.root.geometry("800x600")
        
        self.kbs = {}
        self.processes = {}
        
        self.load_config()
        self.build_ui()
        
        # Ensure cleanup on close
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

        # Minimize hides to the tray where supported (not macOS); the tray
        # menu can start/stop each KB without opening the window.
        self.tray = TrayIcon(
            self.root,
            "kb-manager",
            "Knowledge Base Manager",
            make_icon_image("K", (30, 140, 90)),
            on_quit=self.on_close,
            extra_items=self.tray_kb_items,
        )
        self.update_tray_title()

    def is_running(self, kb_id):
        process = self.processes.get(kb_id)
        return process is not None and process.poll() is None

    def tray_kb_items(self):
        # Menu callbacks run on the tray thread: hand the start/stop to Tk.
        # (pystray counts parameters, so bind kb_id with a closure rather
        # than a default argument.)
        def item_for(kb_id):
            return pystray.MenuItem(
                kb_id,
                lambda: self.tray.post(self.toggle_kb, kb_id),
                checked=lambda item: self.is_running(kb_id),
            )
        return [item_for(kb_id) for kb_id in self.kbs]

    def update_tray_title(self):
        if not getattr(self, "tray", None) or not self.tray.available:
            return
        running = sum(1 for kb_id in self.kbs if self.is_running(kb_id))
        self.tray.set_title(f"Knowledge Base Manager - {running}/{len(self.kbs)} running")
        self.tray.update_menu()

    def load_config(self):
        try:
            with open(CONFIG_FILE, 'r') as f:
                self.kbs = json.load(f).get("knowledge_bases", {})
        except Exception as e:
            print(f"Failed to load config: {e}")
            
    def build_ui(self):
        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill=tk.BOTH, expand=True)
        
        self.tabs = {}
        for kb_id, kb_info in self.kbs.items():
            frame = ttk.Frame(self.notebook)
            self.notebook.add(frame, text=kb_id)
            
            # Control frame
            ctrl_frame = ttk.Frame(frame)
            ctrl_frame.pack(fill=tk.X, padx=5, pady=5)
            
            toggle_btn = ttk.Button(ctrl_frame, text="Start", command=lambda k_id=kb_id: self.toggle_kb(k_id))
            toggle_btn.pack(side=tk.LEFT, padx=5)
            
            open_btn = ttk.Button(ctrl_frame, text="Open", command=lambda k_id=kb_id: self.open_in_browser(k_id), state='disabled')
            open_btn.pack(side=tk.LEFT, padx=5)
            
            status_lbl = ttk.Label(ctrl_frame, text="Status: Stopped")
            status_lbl.pack(side=tk.LEFT, padx=10)
            
            lbl = ttk.Label(ctrl_frame, text=f"Port: {kb_info['port']} | Path: {kb_info.get('kb_dir', 'N/A')}")
            lbl.pack(side=tk.LEFT)
            
            # Log area
            log_area = scrolledtext.ScrolledText(frame, state='disabled', wrap=tk.WORD)
            log_area.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)
            
            self.tabs[kb_id] = {
                'toggle_btn': toggle_btn,
                'open_btn': open_btn,
                'status_lbl': status_lbl,
                'log_area': log_area
            }
            self.update_buttons(kb_id, False)

    def append_log(self, kb_id, text):
        log_area = self.tabs[kb_id]['log_area']
        log_area.config(state='normal')
        log_area.insert(tk.END, text)
        log_area.see(tk.END)
        log_area.config(state='disabled')
        
    def read_stream(self, process, kb_id, stream_name):
        stream = getattr(process, stream_name)
        while True:
            line = stream.readline()
            if not line:
                break
            # Use root.after to safely update the GUI from a thread
            self.root.after(0, self.append_log, kb_id, line.decode('utf-8', errors='replace'))

    def toggle_kb(self, kb_id):
        if kb_id in self.processes and self.processes[kb_id].poll() is None:
            self.stop_kb(kb_id)
        else:
            self.start_kb(kb_id)

    def start_kb(self, kb_id):
        if kb_id in self.processes and self.processes[kb_id].poll() is None:
            return # Already running
            
        kb_info = self.kbs[kb_id]
        cmd = ["uv", "run", "python", "run.py", f"--port={kb_info['port']}", "--no-reload"]
        if kb_info.get("kb_dir"):
            cmd.append(f"--kb-dir={kb_info['kb_dir']}")
            
        try:
            # CREATE_NEW_PROCESS_GROUP flag helps prevent Ctrl+C in terminal from killing this process if we run it from a terminal
            creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
            # On POSIX, start each KB in a new session so killpg only targets that KB process tree.
            popen_kwargs = {
                "stdout": subprocess.PIPE,
                "stderr": subprocess.PIPE,
                "cwd": os.path.dirname(os.path.abspath(__file__)),
                "creationflags": creationflags,
            }
            if sys.platform != "win32":
                popen_kwargs["start_new_session"] = True
            
            process = subprocess.Popen(
                cmd,
                **popen_kwargs
            )
            self.processes[kb_id] = process
            
            # Start threads to read stdout and stderr
            threading.Thread(target=self.read_stream, args=(process, kb_id, 'stdout'), daemon=True).start()
            threading.Thread(target=self.read_stream, args=(process, kb_id, 'stderr'), daemon=True).start()
            
            self.update_buttons(kb_id, True)
            self.append_log(kb_id, f"--- Started {kb_id} (PID: {process.pid}) ---\n")
            
        except Exception as e:
            self.append_log(kb_id, f"Failed to start: {e}\n")

    def kill_process_tree(self, pid):
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)
        else:
            # The KB process is started in its own session on POSIX, so this kills only that tree.
            import signal
            try:
                os.killpg(os.getpgid(pid), signal.SIGKILL)
            except Exception:
                pass

    def stop_kb(self, kb_id):
        if kb_id in self.processes:
            process = self.processes[kb_id]
            if process.poll() is None:
                self.kill_process_tree(process.pid)
                self.append_log(kb_id, f"--- Stopped {kb_id} ---\n")
            self.update_buttons(kb_id, False)
            
    def update_buttons(self, kb_id, is_running):
        tab = self.tabs[kb_id]
        if is_running:
            tab['toggle_btn'].config(text="Stop")
            tab['status_lbl'].config(text="Status: Running")
            tab['open_btn'].config(state='normal')
        else:
            tab['toggle_btn'].config(text="Start")
            tab['status_lbl'].config(text="Status: Stopped")
            tab['open_btn'].config(state='disabled')
        self.update_tray_title()

    def open_in_browser(self, kb_id):
        port = self.kbs[kb_id]['port']
        webbrowser.open(f"http://127.0.0.1:{port}")

    def on_close(self):
        for kb_id, process in self.processes.items():
            if process.poll() is None:
                self.kill_process_tree(process.pid)
        self.tray.stop()
        self.root.destroy()

if __name__ == "__main__":
    root = tk.Tk()
    app = KBManagerApp(root)
    root.mainloop()
