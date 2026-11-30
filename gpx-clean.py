"""GPX File Cleaner - finds waypoints in a GPX file that are likely duplicates.

Pairs that are close together but genuinely different can be marked as OK.
They are saved to an "approved pairs" CSV file and hidden on later runs.

Copyright (c) 2024-2026, Wayne Geiser.  All Rights Reserved.
"""

import csv
import math
import os
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
from tkinter.scrolledtext import ScrolledText
import xml.etree.ElementTree as ET

VERSION = "1.2"
EARTH_RADIUS_MILES = 3958.8
YARDS_PER_MILE = 1760
DEFAULT_THRESHOLD_YARDS = 50
UNNAMED_PREFIX = "(unnamed #"
CSV_HEADER = ["name1", "name2", "note"]


# ---------------------------------------------------------------------------
# Distance and GPX reading
# ---------------------------------------------------------------------------

def haversine_miles(p1, p2):
    """Great-circle distance in miles between two points with 'lat'/'lon' in degrees."""
    lat1 = math.radians(p1["lat"])
    lon1 = math.radians(p1["lon"])
    lat2 = math.radians(p2["lat"])
    lon2 = math.radians(p2["lon"])

    dlat = lat2 - lat1
    dlon = lon2 - lon1

    a = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return EARTH_RADIUS_MILES * c


def local_name(tag):
    """Strip any XML namespace, so GPX 1.0 and 1.1 files both work."""
    return tag.rsplit("}", 1)[-1]


def read_waypoints(path):
    """Return a list of {'lat', 'lon', 'name'} dicts for every <wpt> in the file."""
    root = ET.parse(path).getroot()
    waypoints = []
    for elem in root:
        if local_name(elem.tag) != "wpt":
            continue
        lat = elem.get("lat")
        lon = elem.get("lon")
        if lat is None or lon is None:
            continue

        name = ""
        for child in elem:
            if local_name(child.tag) == "name":
                name = (child.text or "").strip()
                break

        waypoints.append({
            "lat": float(lat),
            "lon": float(lon),
            "name": name or f"{UNNAMED_PREFIX}{len(waypoints) + 1})",
        })
    return waypoints


def find_duplicates(waypoints, threshold_yards, progress=None):
    """Return (wpt1, wpt2, distance_yards) for every pair closer than threshold_yards.

    Points are sorted by latitude so each point is only compared with neighbours
    inside the latitude window, which keeps large files fast.
    """
    threshold_miles = threshold_yards / YARDS_PER_MILE
    max_dlat = math.degrees(threshold_miles / EARTH_RADIUS_MILES)

    pts = sorted(waypoints, key=lambda p: p["lat"])
    n = len(pts)
    dups = []
    for i in range(n):
        for j in range(i + 1, n):
            if pts[j]["lat"] - pts[i]["lat"] > max_dlat:
                break
            dist = haversine_miles(pts[i], pts[j])
            if dist < threshold_miles:
                dups.append((pts[i], pts[j], dist * YARDS_PER_MILE))
        if progress and (i % 500 == 0 or i == n - 1):
            progress(i + 1, n)
    return dups


# ---------------------------------------------------------------------------
# Approved pairs file
# ---------------------------------------------------------------------------

def normalize(name):
    """Compare names ignoring case and extra spaces."""
    return " ".join(name.split()).casefold()


def pair_key(name1, name2):
    """Order-independent key for a pair of names."""
    return tuple(sorted((normalize(name1), normalize(name2))))


def is_unnamed(name):
    return name.startswith(UNNAMED_PREFIX)


def default_approved_path(gpx_path):
    """myrides.gpx -> myrides.approved.csv in the same folder."""
    base, _ext = os.path.splitext(gpx_path)
    return base + ".approved.csv"


def load_approved(path):
    """Return {pair_key: {'name1', 'name2', 'note'}} from the CSV. Missing file = empty."""
    approved = {}
    if not path or not os.path.exists(path):
        return approved
    # utf-8-sig copes with the byte-order mark Excel adds when it saves CSV.
    with open(path, newline="", encoding="utf-8-sig") as f:
        for row in csv.reader(f):
            if len(row) < 2:
                continue
            name1, name2 = row[0].strip(), row[1].strip()
            if not name1 or not name2:
                continue
            if name1.lower() == "name1" and name2.lower() == "name2":
                continue  # header row
            note = row[2].strip() if len(row) > 2 else ""
            approved[pair_key(name1, name2)] = {"name1": name1, "name2": name2, "note": note}
    return approved


def append_approved(path, rows):
    """Add rows ({'name1', 'name2', 'note'}) to the CSV, writing a header if the file is new."""
    is_new = not os.path.exists(path) or os.path.getsize(path) == 0
    with open(path, "a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if is_new:
            writer.writerow(CSV_HEADER)
        for row in rows:
            writer.writerow([row["name1"], row["name2"], row["note"]])


def remove_approved(path, keys):
    """Rewrite the CSV without the given pair keys (used by Undo)."""
    keys = set(keys)
    kept = [row for key, row in load_approved(path).items() if key not in keys]
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(CSV_HEADER)
        for row in kept:
            writer.writerow([row["name1"], row["name2"], row["note"]])


def split_results(dups, approved, waypoints):
    """Separate found pairs into (shown, hidden) and list stale approvals.

    A stale approval is one in the CSV that no longer matches a close pair:
    either a name is missing from the GPX file, or the two points have moved apart.
    """
    shown, hidden = [], []
    found_keys = set()
    for a, b, yards in dups:
        key = pair_key(a["name"], b["name"])
        found_keys.add(key)
        if key in approved:
            hidden.append((a, b, yards))
        else:
            shown.append((a, b, yards))

    names_in_file = {normalize(w["name"]) for w in waypoints}
    stale = []
    for key, row in approved.items():
        if key in found_keys:
            continue
        missing = [n for n in (row["name1"], row["name2"]) if normalize(n) not in names_in_file]
        if missing:
            reason = "not in file: " + ", ".join(missing)
        else:
            reason = "no longer within threshold"
        stale.append((row, reason))
    return shown, hidden, stale


# ---------------------------------------------------------------------------
# GUI
# ---------------------------------------------------------------------------

class CleanerApp:
    def __init__(self, window):
        self.window = window
        self.waypoints = []
        self.pairs = {}         # tree item id -> (wpt1, wpt2, yards)
        self.hidden = []
        self.stale = []
        self.undo_stack = []    # list of batches; each batch = [(item values, pair), ...]
        self.last_path = ""
        self.last_threshold = DEFAULT_THRESHOLD_YARDS
        self.sort_reverse = {}
        window.title("Clean GPX file")
        window.minsize(700, 500)

        for text in (
            "GPX File Cleaner",
            f"Version {VERSION}",
            "Copyright (c) 2024-2026, Wayne Geiser.  All Rights Reserved.",
            "Contact: geiserw@gmail.com",
        ):
            ttk.Label(window, text=text).pack()

        files = ttk.Frame(window, padding=(10, 8))
        files.pack(fill="x")
        files.columnconfigure(1, weight=1)

        ttk.Label(files, text="Input GPX:").grid(row=0, column=0, sticky="w")
        self.input_entry = ttk.Entry(files, width=60)
        self.input_entry.grid(row=0, column=1, sticky="ew", padx=4, pady=2)
        ttk.Button(files, text="Browse", command=self.browse_input_file).grid(row=0, column=2)

        ttk.Label(files, text="Approved pairs:").grid(row=1, column=0, sticky="w")
        self.approved_entry = ttk.Entry(files, width=60)
        self.approved_entry.grid(row=1, column=1, sticky="ew", padx=4, pady=2)
        ttk.Button(files, text="Browse", command=self.browse_approved_file).grid(row=1, column=2)

        ttk.Label(files, text="Duplicate threshold (yards):").grid(row=2, column=0, sticky="w")
        self.threshold_var = tk.StringVar(value=str(DEFAULT_THRESHOLD_YARDS))
        ttk.Entry(files, textvariable=self.threshold_var, width=8).grid(
            row=2, column=1, sticky="w", padx=4, pady=2)

        ttk.Button(window, text="Find Duplicates", command=self.run_check).pack(pady=(0, 6))

        self.progress_bar = ttk.Progressbar(window, mode="determinate")
        self.progress_bar.pack(fill="x", padx=10)

        self.status_label = ttk.Label(window, text="Select a GPX file to begin.")
        self.status_label.pack(pady=4)

        # Results table
        table = ttk.Frame(window, padding=(10, 0))
        table.pack(fill="both", expand=True)
        columns = ("name1", "name2", "distance")
        self.tree = ttk.Treeview(table, columns=columns, show="headings", selectmode="extended")
        headings = {"name1": "Waypoint 1", "name2": "Waypoint 2", "distance": "Distance (yd)"}
        for col in columns:
            self.tree.heading(col, text=headings[col], command=lambda c=col: self.sort_by(c))
        self.tree.column("name1", width=260)
        self.tree.column("name2", width=260)
        self.tree.column("distance", width=110, anchor="e")
        scroll = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.tree.bind("<Double-1>", self.show_details)

        buttons = ttk.Frame(window, padding=(10, 6))
        buttons.pack(fill="x")
        self.mark_button = ttk.Button(
            buttons, text="Mark Selected as OK", command=self.mark_selected, state="disabled")
        self.mark_button.pack(side="left")
        self.undo_button = ttk.Button(
            buttons, text="Undo", command=self.undo_last, state="disabled")
        self.undo_button.pack(side="left", padx=4)
        self.save_button = ttk.Button(
            buttons, text="Save Report...", command=self.save_report, state="disabled")
        self.save_button.pack(side="left")

        self.summary_label = ttk.Label(window, text="")
        self.summary_label.pack(anchor="w", padx=10)

        ttk.Label(window, text="Stale approvals (in the approved-pairs file but no longer found):").pack(
            anchor="w", padx=10, pady=(6, 0))
        self.stale_text = ScrolledText(window, height=5)
        self.stale_text.pack(fill="x", padx=10, pady=(0, 10))

    # ----- file choosers -----

    def browse_input_file(self):
        path = filedialog.askopenfilename(filetypes=[("GPX Files", "*.gpx"), ("All Files", "*.*")])
        if path:
            self.input_entry.delete(0, tk.END)
            self.input_entry.insert(0, path)
            if not self.approved_entry.get().strip():
                self.approved_entry.insert(0, default_approved_path(path))

    def browse_approved_file(self):
        # A save dialog lets you pick an existing file or name a new one.
        path = filedialog.asksaveasfilename(
            defaultextension=".csv",
            filetypes=[("CSV Files", "*.csv"), ("All Files", "*.*")],
            confirmoverwrite=False,
            title="Choose or create an approved-pairs file",
        )
        if path:
            self.approved_entry.delete(0, tk.END)
            self.approved_entry.insert(0, path)

    def approved_path(self):
        return self.approved_entry.get().strip()

    # ----- running a check -----

    def set_progress(self, done, total):
        self.progress_bar["maximum"] = total
        self.progress_bar["value"] = done
        self.status_label.config(text=f"Checking waypoint {done:,} of {total:,}...")
        self.window.update_idletasks()

    def run_check(self):
        path = self.input_entry.get().strip()
        if not path:
            messagebox.showwarning("No file", "Please choose a GPX file first.")
            return
        try:
            threshold = float(self.threshold_var.get())
            if threshold <= 0:
                raise ValueError
        except ValueError:
            messagebox.showerror("Bad threshold", "Threshold must be a positive number of yards.")
            return

        self.status_label.config(text="Reading file...")
        self.window.update_idletasks()
        try:
            self.waypoints = read_waypoints(path)
        except (OSError, ET.ParseError, ValueError) as err:
            messagebox.showerror("Could not read file", str(err))
            self.status_label.config(text="Error reading file.")
            return

        try:
            approved = load_approved(self.approved_path())
        except (OSError, csv.Error, UnicodeDecodeError) as err:
            messagebox.showerror("Could not read approved-pairs file", str(err))
            self.status_label.config(text="Error reading approved-pairs file.")
            return

        dups = find_duplicates(self.waypoints, threshold, progress=self.set_progress)
        shown, self.hidden, self.stale = split_results(dups, approved, self.waypoints)

        self.last_path = path
        self.last_threshold = threshold
        self.undo_stack.clear()
        self.undo_button.config(state="disabled")

        self.tree.delete(*self.tree.get_children())
        self.pairs.clear()
        for pair in shown:
            self.insert_pair(pair)

        self.stale_text.delete("1.0", tk.END)
        if self.stale:
            for row, reason in self.stale:
                self.stale_text.insert(tk.END, f"{row['name1']}  <->  {row['name2']}   ({reason})\n")
        else:
            self.stale_text.insert(tk.END, "None.\n")

        self.status_label.config(text=f"Done: {len(self.waypoints):,} waypoints checked.")
        self.update_summary()
        self.mark_button.config(state="normal")
        self.save_button.config(state="normal")

    def insert_pair(self, pair):
        a, b, yards = pair
        item = self.tree.insert("", tk.END, values=(a["name"], b["name"], f"{yards:.1f}"))
        self.pairs[item] = pair
        return item

    def update_summary(self):
        self.summary_label.config(
            text=(f"Found {len(self.pairs):,} possible duplicates "
                  f"({len(self.hidden):,} approved pairs hidden, "
                  f"{len(self.stale):,} stale approvals)"))

    # ----- table interaction -----

    def sort_by(self, col):
        reverse = self.sort_reverse.get(col, False)
        items = list(self.tree.get_children())
        if col == "distance":
            items.sort(key=lambda i: self.pairs[i][2], reverse=reverse)
        else:
            items.sort(key=lambda i: self.tree.set(i, col).casefold(), reverse=reverse)
        for index, item in enumerate(items):
            self.tree.move(item, "", index)
        self.sort_reverse[col] = not reverse

    def show_details(self, event):
        item = self.tree.identify_row(event.y)
        if not item:
            return
        a, b, yards = self.pairs[item]
        messagebox.showinfo(
            "Waypoint details",
            (
                f"{a['name']}\n    {a['lat']:.6f}, {a['lon']:.6f}\n\n"
                f"{b['name']}\n    {b['lat']:.6f}, {b['lon']:.6f}\n\n"
                f"Distance: {yards:.1f} yards"
            ),
        )

    # ----- marking pairs as OK -----

    def mark_selected(self):
        selected = list(self.tree.selection())
        if not selected:
            messagebox.showinfo("Nothing selected", "Click one or more rows first.")
            return

        unnamed = [
            i for i in selected
            if is_unnamed(self.pairs[i][0]["name"]) or is_unnamed(self.pairs[i][1]["name"])
        ]
        if unnamed:
            messagebox.showwarning(
                "Unnamed waypoints",
                (
                    f"{len(unnamed)} selected pair(s) include a waypoint with no name. "
                    "They can't be approved because their numbers change when the file changes. "
                    "Give those waypoints names in your mapping software first."
                ),
            )
            selected = [i for i in selected if i not in unnamed]
            if not selected:
                return

        path = self.approved_path()
        if not path:
            path = filedialog.asksaveasfilename(
                defaultextension=".csv",
                filetypes=[("CSV Files", "*.csv")],
                initialfile=os.path.basename(default_approved_path(self.last_path)),
                confirmoverwrite=False,
                title="Save approved pairs to...",
            )
            if not path:
                return
            self.approved_entry.delete(0, tk.END)
            self.approved_entry.insert(0, path)

        note = simpledialog.askstring(
            "Mark as OK",
            f"Optional note for {len(selected)} pair(s)\n(e.g. 'different businesses across the road'):",
            parent=self.window)
        if note is None:
            return  # cancelled

        rows = [
            {"name1": self.pairs[i][0]["name"], "name2": self.pairs[i][1]["name"], "note": note.strip()}
            for i in selected
        ]
        try:
            append_approved(path, rows)
        except OSError as err:
            messagebox.showerror(
                "Could not save",
                f"{err}\n\nIf the file is open in Excel, close it and try again.")
            return

        batch = []
        for item in selected:
            batch.append(self.pairs.pop(item))
            self.tree.delete(item)
        self.hidden.extend(batch)
        self.undo_stack.append(batch)
        self.undo_button.config(state="normal")
        self.status_label.config(text=f"Marked {len(batch)} pair(s) as OK.")
        self.update_summary()

    def undo_last(self):
        if not self.undo_stack:
            return
        batch = self.undo_stack.pop()
        keys = [pair_key(a["name"], b["name"]) for a, b, _ in batch]
        try:
            remove_approved(self.approved_path(), keys)
        except OSError as err:
            self.undo_stack.append(batch)
            messagebox.showerror(
                "Could not undo",
                f"{err}\n\nIf the file is open in Excel, close it and try again.")
            return

        for pair in batch:
            if pair in self.hidden:
                self.hidden.remove(pair)
            self.tree.selection_add(self.insert_pair(pair))
        if not self.undo_stack:
            self.undo_button.config(state="disabled")
        self.status_label.config(text=f"Undid {len(batch)} approval(s).")
        self.update_summary()

    # ----- report -----

    def build_report(self):
        lines = [
            f"File: {self.last_path}",
            f"Approved pairs file: {self.approved_path() or '(none)'}",
            f"Waypoints read: {len(self.waypoints):,}",
            f"Threshold: {self.last_threshold:g} yards",
            "",
            "Possible duplicates:",
        ]
        for item in self.tree.get_children():
            a, b, yards = self.pairs[item]
            lines.append(f"  {a['name']}  <->  {b['name']}:  {yards:.1f} yards apart")
        lines.append("")
        lines.append(
            f"Found {len(self.pairs):,} possible duplicates "
            f"({len(self.hidden):,} approved pairs hidden)"
        )
        if self.stale:
            lines.append("")
            lines.append("Stale approvals:")
            for row, reason in self.stale:
                lines.append(f"  {row['name1']}  <->  {row['name2']}  ({reason})")
        return "\n".join(lines)

    def save_report(self):
        path = filedialog.asksaveasfilename(
            defaultextension=".txt", filetypes=[("Text Files", "*.txt")])
        if path:
            with open(path, "w", encoding="utf-8") as f:
                f.write(self.build_report())
            self.status_label.config(text=f"Report saved to {path}")


if __name__ == "__main__":
    root_window = tk.Tk()
    CleanerApp(root_window)
    root_window.mainloop()
