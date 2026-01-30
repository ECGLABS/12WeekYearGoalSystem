# app.py
# 12-Week (now expandable) Year Goal Flow App
#
# What this version does (per your list):
# 1) Light/Dark mode toggle
# 2) Month view: "Add Month" button -> adds 4 weeks + 28 days + a new monthly goal
#    and updates the week dropdown + Weeks/Days views accordingly.
# 3) Clicking individual days works (Flow + Days view)
# 4) Days view shows more days as weeks progress (scrollable: Week 1..Current Week,
#    plus any extra weeks you added)
# 5) Lower-right shows current system day/week relative to cycle start (not selection)
# 6) If time has moved on, previous weeks become viewable but uneditable.
#
# Run:
#   pip install pyqt5
#   python app.py

import sys
import sqlite3
from datetime import date, timedelta, datetime
from functools import partial

from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget,
    QVBoxLayout, QHBoxLayout, QGridLayout,
    QLabel, QPushButton, QLineEdit, QTextEdit, QCheckBox,
    QListWidget, QListWidgetItem, QMessageBox, QInputDialog,
    QFrame, QComboBox, QTabWidget, QScrollArea,
    QDialog, QDialogButtonBox, QRadioButton, QButtonGroup
)

DB_PATH = "twelve_week_year.db"


# -----------------------------
# Date helpers
# -----------------------------
def parse_iso(d: str) -> date:
    y, m, dd = d.split("-")
    return date(int(y), int(m), int(dd))


def fmt_date_short(d: date) -> str:
    return d.strftime("%a %m/%d")


def week_range(cycle_start: date, week_num: int):
    ws = cycle_start + timedelta(days=(week_num - 1) * 7)
    we = ws + timedelta(days=6)
    return ws, we


def month_from_week(week_num: int) -> int:
    # 4 weeks per month
    return ((week_num - 1) // 4) + 1


def month_range(cycle_start: date, month_num: int):
    start_week = 1 + (month_num - 1) * 4
    end_week = start_week + 3
    ms, _ = week_range(cycle_start, start_week)
    _, me = week_range(cycle_start, end_week)
    return ms, me


def day_date(cycle_start: date, week_num: int, day_num: int) -> date:
    return cycle_start + timedelta(days=(week_num - 1) * 7 + (day_num - 1))


def clamp(n, lo, hi):
    return max(lo, min(hi, n))


# -----------------------------
# Database + migrations
# -----------------------------
def db_connect():
    return sqlite3.connect(DB_PATH)


def table_has_column(cur, table: str, col: str) -> bool:
    cur.execute(f"PRAGMA table_info({table})")
    cols = [r[1] for r in cur.fetchall()]
    return col in cols


def db_init_and_migrate():
    with db_connect() as con:
        cur = con.cursor()

        # Base tables
        cur.execute("""
        CREATE TABLE IF NOT EXISTS cycles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            start_date TEXT NOT NULL,
            end_date TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active'
        )
        """)

        # Add expandable cycle length columns if missing
        if not table_has_column(cur, "cycles", "weeks_total"):
            cur.execute("ALTER TABLE cycles ADD COLUMN weeks_total INTEGER NOT NULL DEFAULT 12")
        if not table_has_column(cur, "cycles", "months_total"):
            cur.execute("ALTER TABLE cycles ADD COLUMN months_total INTEGER NOT NULL DEFAULT 3")

        cur.execute("""
        CREATE TABLE IF NOT EXISTS goals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            cycle_id INTEGER NOT NULL,
            scope TEXT NOT NULL,                 -- 'weekly' | 'monthly'
            week_number INTEGER,                 -- 1..N (weekly)
            month_number INTEGER,                -- 1..M (monthly)
            title TEXT NOT NULL DEFAULT '',
            definition_of_done TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'open', -- open | done | archived
            done_at TEXT,
            FOREIGN KEY(cycle_id) REFERENCES cycles(id)
        )
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS actions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            goal_id INTEGER NOT NULL,
            text TEXT NOT NULL,
            is_done INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY(goal_id) REFERENCES goals(id)
        )
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS daily_goals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            cycle_id INTEGER NOT NULL,
            week_number INTEGER NOT NULL,
            day_number INTEGER NOT NULL,
            day_date TEXT NOT NULL,
            text TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'unset', -- unset | open | accomplished | failed
            UNIQUE(cycle_id, week_number, day_number),
            FOREIGN KEY(cycle_id) REFERENCES cycles(id)
        )
        """)


def ensure_active_cycle():
    """Create an active cycle if none exists. If exists, backfill missing rows and normalize weeks/months totals."""
    with db_connect() as con:
        cur = con.cursor()
        cur.execute("""
            SELECT id, name, start_date, end_date, weeks_total, months_total
            FROM cycles
            WHERE status='active'
            ORDER BY id DESC
            LIMIT 1
        """)
        row = cur.fetchone()

        if row:
            cycle_id, name, start_iso, end_iso, weeks_total, months_total = row
            start = parse_iso(start_iso)

            # Normalize totals (older DBs may have NULL / defaults not applied)
            if not weeks_total or weeks_total < 1:
                weeks_total = 12
            if not months_total or months_total < 1:
                months_total = max(1, (weeks_total + 3) // 4)

            # Backfill everything that might be missing
            ensure_weekly_goal_rows(cycle_id, weeks_total)
            ensure_monthly_goal_rows(cycle_id, months_total)
            ensure_daily_rows(cycle_id, start, weeks_total)

            # Keep end_date consistent with weeks_total
            end = start + timedelta(days=weeks_total * 7 - 1)
            cur.execute("""
                UPDATE cycles
                SET weeks_total=?, months_total=?, end_date=?
                WHERE id=?
            """, (weeks_total, months_total, end.isoformat(), cycle_id))

            return cycle_id, name, start_iso, end.isoformat(), weeks_total, months_total

        # Create new cycle
        start = date.today()
        weeks_total = 12
        months_total = 3
        end = start + timedelta(days=weeks_total * 7 - 1)
        name = f"Cycle starting {start.isoformat()}"

        cur.execute("""
            INSERT INTO cycles (name, start_date, end_date, status, weeks_total, months_total)
            VALUES (?, ?, ?, 'active', ?, ?)
        """, (name, start.isoformat(), end.isoformat(), weeks_total, months_total))
        cycle_id = cur.lastrowid

        ensure_weekly_goal_rows(cycle_id, weeks_total)
        ensure_monthly_goal_rows(cycle_id, months_total)
        ensure_daily_rows(cycle_id, start, weeks_total)

        return cycle_id, name, start.isoformat(), end.isoformat(), weeks_total, months_total


def ensure_weekly_goal_rows(cycle_id: int, weeks_total: int):
    with db_connect() as con:
        cur = con.cursor()
        for wk in range(1, weeks_total + 1):
            cur.execute("""
                INSERT OR IGNORE INTO goals (cycle_id, scope, week_number, title, definition_of_done, status)
                VALUES (?, 'weekly', ?, '', '', 'open')
            """, (cycle_id, wk))


def ensure_monthly_goal_rows(cycle_id: int, months_total: int):
    with db_connect() as con:
        cur = con.cursor()
        for mn in range(1, months_total + 1):
            cur.execute("""
                INSERT OR IGNORE INTO goals (cycle_id, scope, month_number, title, definition_of_done, status)
                VALUES (?, 'monthly', ?, '', '', 'open')
            """, (cycle_id, mn))


def ensure_daily_rows(cycle_id: int, cycle_start: date, weeks_total: int):
    with db_connect() as con:
        cur = con.cursor()
        for wk in range(1, weeks_total + 1):
            for dn in range(1, 8):
                d_iso = day_date(cycle_start, wk, dn).isoformat()
                cur.execute("""
                    INSERT OR IGNORE INTO daily_goals (cycle_id, week_number, day_number, day_date, text, status)
                    VALUES (?, ?, ?, ?, '', 'unset')
                """, (cycle_id, wk, dn, d_iso))


def get_cycle_meta(cycle_id: int):
    with db_connect() as con:
        cur = con.cursor()
        cur.execute("SELECT start_date, weeks_total, months_total FROM cycles WHERE id=?", (cycle_id,))
        row = cur.fetchone()
        if not row:
            raise RuntimeError("Cycle not found")
        return parse_iso(row[0]), int(row[1]), int(row[2])


def add_month_to_cycle(cycle_id: int):
    """Adds 4 weeks + 1 month to the active cycle, extending end_date and pre-creating rows."""
    with db_connect() as con:
        cur = con.cursor()
        cur.execute("SELECT start_date, weeks_total, months_total FROM cycles WHERE id=?", (cycle_id,))
        row = cur.fetchone()
        if not row:
            return False, "Cycle not found"

        start = parse_iso(row[0])
        weeks_total = int(row[1])
        months_total = int(row[2])

        # Add one month = 4 weeks
        new_weeks_total = weeks_total + 4
        new_months_total = months_total + 1
        new_end = start + timedelta(days=new_weeks_total * 7 - 1)

        cur.execute("""
            UPDATE cycles
            SET weeks_total=?, months_total=?, end_date=?
            WHERE id=?
        """, (new_weeks_total, new_months_total, new_end.isoformat(), cycle_id))

    # Create rows for the new range
    ensure_weekly_goal_rows(cycle_id, new_weeks_total)
    ensure_monthly_goal_rows(cycle_id, new_months_total)
    ensure_daily_rows(cycle_id, start, new_weeks_total)

    return True, None


def get_goal(cycle_id, scope, week_number=None, month_number=None):
    with db_connect() as con:
        cur = con.cursor()
        if scope == "weekly":
            cur.execute("""
                SELECT id, title, definition_of_done, status
                FROM goals
                WHERE cycle_id=? AND scope='weekly' AND week_number=?
            """, (cycle_id, week_number))
        else:
            cur.execute("""
                SELECT id, title, definition_of_done, status
                FROM goals
                WHERE cycle_id=? AND scope='monthly' AND month_number=?
            """, (cycle_id, month_number))
        return cur.fetchone()


def update_goal(goal_id, title, definition):
    with db_connect() as con:
        con.execute("UPDATE goals SET title=?, definition_of_done=? WHERE id=?", (title, definition, goal_id))


def set_goal_done(goal_id, is_done: bool):
    with db_connect() as con:
        if is_done:
            con.execute("UPDATE goals SET status='done', done_at=date('now') WHERE id=?", (goal_id,))
        else:
            con.execute("UPDATE goals SET status='open', done_at=NULL WHERE id=?", (goal_id,))


def list_actions(goal_id):
    with db_connect() as con:
        cur = con.cursor()
        cur.execute("SELECT id, text, is_done FROM actions WHERE goal_id=? ORDER BY id ASC", (goal_id,))
        return cur.fetchall()


def add_action(goal_id, text):
    with db_connect() as con:
        con.execute("INSERT INTO actions (goal_id, text, is_done) VALUES (?, ?, 0)", (goal_id, text))


def toggle_action_done(action_id, is_done: bool):
    with db_connect() as con:
        con.execute("UPDATE actions SET is_done=? WHERE id=?", (1 if is_done else 0, action_id))


def update_action_text(action_id, text: str):
    with db_connect() as con:
        con.execute("UPDATE actions SET text=? WHERE id=?", (text, action_id))


def delete_action(action_id):
    with db_connect() as con:
        con.execute("DELETE FROM actions WHERE id=?", (action_id,))


def get_daily_goal(cycle_id, week_num: int, day_num: int):
    with db_connect() as con:
        cur = con.cursor()
        cur.execute("""
            SELECT id, day_date, text, status
            FROM daily_goals
            WHERE cycle_id=? AND week_number=? AND day_number=?
        """, (cycle_id, week_num, day_num))
        return cur.fetchone()


def update_daily_goal(daily_id: int, text: str, status: str):
    with db_connect() as con:
        con.execute("UPDATE daily_goals SET text=?, status=? WHERE id=?", (text, status, daily_id))


# -----------------------------
# Themes
# -----------------------------
DARK_QSS = """
QWidget { background: #121212; color: #EAEAEA; }
QLabel { color: #EAEAEA; }
QLineEdit, QTextEdit, QListWidget, QComboBox {
    background: #1C1C1C;
    color: #EAEAEA;
    border: 1px solid #2E2E2E;
    border-radius: 6px;
    padding: 6px;
}
QPushButton {
    background: #222;
    border: 1px solid #333;
    border-radius: 6px;
    padding: 8px 10px;
    font-weight: 800;
}
QPushButton:hover { background: #2A2A2A; }
QTabBar::tab {
    background: #1C1C1C;
    padding: 10px 14px;
    font-weight: 900;
    border: 1px solid #2E2E2E;
    border-bottom: none;
}
QTabBar::tab:selected { background: #262626; }
QStatusBar { background: #0F0F0F; border-top: 1px solid #2E2E2E; }
"""

LIGHT_QSS = """
QWidget { background: #F4F4F4; color: #111; }
QLabel { color: #111; }
QLineEdit, QTextEdit, QListWidget, QComboBox {
    background: #FFFFFF;
    color: #111;
    border: 1px solid #D0D0D0;
    border-radius: 6px;
    padding: 6px;
}
QPushButton {
    background: #FFFFFF;
    border: 1px solid #CFCFCF;
    border-radius: 6px;
    padding: 8px 10px;
    font-weight: 800;
}
QPushButton:hover { background: #F0F0F0; }
QTabBar::tab {
    background: #FFFFFF;
    padding: 10px 14px;
    font-weight: 900;
    border: 1px solid #D0D0D0;
    border-bottom: none;
}
QTabBar::tab:selected { background: #EFEFEF; }
QStatusBar { background: #EFEFEF; border-top: 1px solid #D0D0D0; }
"""

# Week color palettes (rotate)
WEEK_THEMES = [
    ("#177F63", "#2B5F93", "#7ED321"),
    ("#146B54", "#2A588A", "#82D927"),
    ("#125F4B", "#264F7E", "#8BE52D"),
    ("#0F5441", "#234774", "#92EE33"),
    ("#1B7A6E", "#2E6798", "#7ED321"),
    ("#16695E", "#2A5D8D", "#82D927"),
    ("#125C52", "#265382", "#8BE52D"),
    ("#104F46", "#234A78", "#92EE33"),
]


# -----------------------------
# UI components
# -----------------------------
class GoalCard(QFrame):
    def __init__(self, header_text: str, bg_color: str):
        super().__init__()
        self.goal_id = None
        self._updating_actions_ui = False
        self._bg = bg_color

        self.setLayout(QVBoxLayout())
        self.layout().setContentsMargins(18, 18, 18, 18)
        self.layout().setSpacing(10)

        self.header = QLabel(header_text)
        self.header.setAlignment(Qt.AlignCenter)
        self.layout().addWidget(self.header)

        self.goal_title = QLineEdit()
        self.goal_title.setPlaceholderText("Goal title…")
        self.layout().addWidget(self._labeled("Goal", self.goal_title))

        self.goal_def = QTextEdit()
        self.goal_def.setPlaceholderText("Definition of done…")
        self.goal_def.setFixedHeight(92)
        self.layout().addWidget(self._labeled("Definition of Done", self.goal_def))

        row = QHBoxLayout()
        self.done_checkbox = QCheckBox("Done")
        self.save_btn = QPushButton("Save")
        row.addWidget(self.done_checkbox)
        row.addStretch(1)
        row.addWidget(self.save_btn)
        self.layout().addLayout(row)

        self.actions_list = QListWidget()
        self.actions_list.setMinimumHeight(220)
        self.layout().addWidget(self._labeled("Actions (check off + edit inline)", self.actions_list))

        act_row = QHBoxLayout()
        self.add_action_btn = QPushButton("Add Action")
        self.del_action_btn = QPushButton("Delete Selected")
        act_row.addWidget(self.add_action_btn)
        act_row.addWidget(self.del_action_btn)
        self.layout().addLayout(act_row)

        self.apply_theme(bg_color)

    def set_header(self, text: str):
        self.header.setText(text)

    def apply_theme(self, bg_color: str):
        self._bg = bg_color
        self.setObjectName("GoalCard")
        self.setStyleSheet(f"""
            QFrame#GoalCard {{
                background: {bg_color};
                border-radius: 10px;
            }}
            QLabel {{
                color: white;
                font-weight: 900;
                font-size: 16px;
            }}
            QLabel#sub {{
                color: rgba(255,255,255,0.88);
                font-weight: 800;
                font-size: 12px;
            }}
            QLineEdit, QTextEdit, QListWidget {{
                background: rgba(255,255,255,0.12);
                color: white;
                border: 1px solid rgba(255,255,255,0.18);
                border-radius: 7px;
                padding: 8px;
            }}
            QLineEdit::placeholder {{
                color: rgba(255,255,255,0.65);
            }}
            QCheckBox {{
                color: white;
                font-weight: 900;
            }}
            QPushButton {{
                background: rgba(255,255,255,0.18);
                color: white;
                font-weight: 900;
                border: 1px solid rgba(255,255,255,0.22);
                border-radius: 7px;
                padding: 8px 12px;
            }}
            QPushButton:hover {{
                background: rgba(255,255,255,0.28);
            }}
        """)

    def _labeled(self, label_text, widget):
        w = QWidget()
        lay = QVBoxLayout()
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        lab = QLabel(label_text)
        lab.setObjectName("sub")
        lay.addWidget(lab)
        lay.addWidget(widget)
        w.setLayout(lay)
        return w


class DayButton(QPushButton):
    def __init__(self, week_num: int, day_num: int, bg: str):
        super().__init__()
        self.week_num = week_num
        self.day_num = day_num
        self.setFixedSize(160, 70)
        self.setCursor(Qt.PointingHandCursor)
        self.apply_theme(bg)

    def apply_theme(self, bg: str):
        self.setStyleSheet(f"""
            QPushButton {{
                background: {bg};
                color: black;
                font-weight: 900;
                border-radius: 6px;
                text-align: center;
            }}
            QPushButton:hover {{
                background: {bg};
            }}
        """)

    def set_display(self, date_label: str, day_label: str, set_label: str, mark: str):
        line2 = f"{day_label}  {mark}".strip()
        self.setText(f"{date_label}\n{line2}\n{set_label}")


class DailyGoalDialog(QDialog):
    def __init__(self, parent, title: str, existing_text: str, existing_status: str, read_only: bool):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)
        self.resize(520, 360)

        layout = QVBoxLayout()

        info = QLabel("Set the daily goal, then mark outcome. Unset = no goal for that day.")
        info.setStyleSheet("font-weight: 800;")
        layout.addWidget(info)

        self.text = QTextEdit()
        self.text.setPlaceholderText("Daily goal… (specific, short, doable)")
        self.text.setPlainText(existing_text or "")
        self.text.setFixedHeight(160)
        layout.addWidget(self.text)

        layout.addWidget(QLabel("Status"))

        self.rb_unset = QRadioButton("Unset (no daily goal)")
        self.rb_open = QRadioButton("Set (not completed yet)")
        self.rb_acc = QRadioButton("Accomplished (✓)")
        self.rb_fail = QRadioButton("Failed (X)")

        self.group = QButtonGroup(self)
        for rb in (self.rb_unset, self.rb_open, self.rb_acc, self.rb_fail):
            self.group.addButton(rb)
            layout.addWidget(rb)

        status = existing_status or "unset"
        if status == "open":
            self.rb_open.setChecked(True)
        elif status == "accomplished":
            self.rb_acc.setChecked(True)
        elif status == "failed":
            self.rb_fail.setChecked(True)
        else:
            self.rb_unset.setChecked(True)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        if read_only:
            buttons = QDialogButtonBox(QDialogButtonBox.Close)

        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self.setLayout(layout)

        if read_only:
            self.text.setReadOnly(True)
            for rb in (self.rb_unset, self.rb_open, self.rb_acc, self.rb_fail):
                rb.setEnabled(False)

    def result_data(self):
        txt = self.text.toPlainText().strip()
        if self.rb_open.isChecked():
            st = "open"
        elif self.rb_acc.isChecked():
            st = "accomplished"
        elif self.rb_fail.isChecked():
            st = "failed"
        else:
            st = "unset"

        if st == "unset":
            txt = ""
        if st == "unset" and txt:
            st = "open"

        return txt, st


# -----------------------------
# Main Window
# -----------------------------
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("12 Week Year - Flow Goals")
        self.resize(1600, 860)

        db_init_and_migrate()
        self.cycle_id, self.cycle_name, self.cycle_start_iso, self.cycle_end_iso, self.weeks_total, self.months_total = ensure_active_cycle()
        self.cycle_start = parse_iso(self.cycle_start_iso)

        self.selected_week = 1
        self.dark_mode = True

        # Root
        root = QWidget()
        root_layout = QVBoxLayout()
        root_layout.setContentsMargins(12, 12, 12, 12)
        root_layout.setSpacing(10)
        root.setLayout(root_layout)
        self.setCentralWidget(root)

        # Top bar: theme toggle
        topbar = QHBoxLayout()
        self.theme_btn = QPushButton("Switch to Light Mode")
        self.theme_btn.clicked.connect(self.toggle_theme)
        topbar.addWidget(self.theme_btn)
        topbar.addStretch(1)
        root_layout.addLayout(topbar)

        # Tabs
        self.tabs = QTabWidget()
        root_layout.addWidget(self.tabs)

        self.tab_flow = QWidget()
        self.tab_days = QWidget()
        self.tab_weeks = QWidget()
        self.tab_months = QWidget()
        self.tabs.addTab(self.tab_flow, "Flow")
        self.tabs.addTab(self.tab_days, "Days")
        self.tabs.addTab(self.tab_weeks, "Weeks")
        self.tabs.addTab(self.tab_months, "Months")

        # Status bar: lower-right current day/week
        self.status_left = QLabel("")
        self.status_right = QLabel("")
        self.statusBar().addWidget(self.status_left, 1)
        self.statusBar().addPermanentWidget(self.status_right)

        # Build tabs
        self.build_flow_tab()
        self.build_days_tab()
        self.build_weeks_tab()
        self.build_months_tab()

        # Apply theme
        self.apply_theme()

        # Timer for system day/week (and locking)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick_time)
        self.timer.start(30_000)  # every 30s
        self.tick_time()

        # Initial load
        self.refresh_all_meta()
        self.load_week(1)

    # --------- system time -> current week/day relative to cycle start ----------
    def compute_current_week_day(self):
        today = date.today()
        delta_days = (today - self.cycle_start).days
        if delta_days < 0:
            return 0, 0, today  # before cycle starts
        current_week = (delta_days // 7) + 1
        current_day_in_week = (delta_days % 7) + 1
        return current_week, current_day_in_week, today

    def tick_time(self):
        # refresh meta + lock state
        self.refresh_all_meta()
        cw, cd, today = self.compute_current_week_day()
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
        if cw <= 0:
            self.status_right.setText(f"System: {now_str} | Cycle not started yet")
        else:
            self.status_right.setText(f"System: {now_str} | Current Week: {cw} Day: {cd}")

        # If user is looking at a past week, ensure it's view-only
        self.apply_lock_state_to_current_views()

    # -----------------------------
    # Theme
    # -----------------------------
    def apply_theme(self):
        app = QApplication.instance()
        app.setStyleSheet(DARK_QSS if self.dark_mode else LIGHT_QSS)
        self.theme_btn.setText("Switch to Light Mode" if self.dark_mode else "Switch to Dark Mode")

    def toggle_theme(self):
        self.dark_mode = not self.dark_mode
        self.apply_theme()

    # -----------------------------
    # Build tabs
    # -----------------------------
    def build_flow_tab(self):
        grid = QGridLayout()
        grid.setContentsMargins(18, 18, 18, 18)
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(12)
        self.tab_flow.setLayout(grid)

        # Left: cycle info + week dropdown
        self.cycle_label = QLabel("")
        self.cycle_label.setStyleSheet("font-weight: 900;")
        grid.addWidget(self.cycle_label, 0, 0, 1, 1)

        self.week_combo = QComboBox()
        self.week_combo.currentIndexChanged.connect(self.on_week_combo_changed)
        grid.addWidget(self.week_combo, 0, 1, 1, 1)

        # Days column (for selected week)
        self.flow_days_col = QVBoxLayout()
        self.flow_day_buttons = []
        for dn in range(1, 8):
            btn = DayButton(week_num=1, day_num=dn, bg=WEEK_THEMES[0][2])
            btn.clicked.connect(partial(self.on_day_clicked, btn))
            self.flow_day_buttons.append(btn)
            self.flow_days_col.addWidget(btn)
        self.flow_days_col.addStretch(1)
        grid.addLayout(self.flow_days_col, 1, 0, 1, 1)

        # Weekly and Monthly cards
        self.weekly_card = GoalCard("Weekly Goal", WEEK_THEMES[0][0])
        self.monthly_card = GoalCard("Monthly Goal", WEEK_THEMES[0][1])
        grid.addWidget(self.weekly_card, 1, 1, 1, 1)
        grid.addWidget(self.monthly_card, 1, 2, 1, 2)

        # Wire weekly/monthly card actions
        self.wire_goal_card(self.weekly_card)
        self.wire_goal_card(self.monthly_card)

    def build_days_tab(self):
        # Days view shows ALL days up to max(current week, weeks_total) in a scroll area
        lay = QVBoxLayout()
        lay.setContentsMargins(18, 18, 18, 18)
        lay.setSpacing(12)

        header_row = QHBoxLayout()
        self.days_header = QLabel("Days")
        self.days_header.setStyleSheet("font-weight: 900; font-size: 14px;")
        header_row.addWidget(self.days_header)
        header_row.addStretch(1)
        lay.addLayout(header_row)

        self.days_scroll = QScrollArea()
        self.days_scroll.setWidgetResizable(True)

        self.days_scroll_inner = QWidget()
        self.days_scroll_layout = QVBoxLayout()
        self.days_scroll_layout.setContentsMargins(0, 0, 0, 0)
        self.days_scroll_layout.setSpacing(10)
        self.days_scroll_inner.setLayout(self.days_scroll_layout)

        self.days_scroll.setWidget(self.days_scroll_inner)
        lay.addWidget(self.days_scroll)

        self.tab_days.setLayout(lay)

    def build_weeks_tab(self):
        wrap = QHBoxLayout()
        wrap.setContentsMargins(18, 18, 18, 18)
        wrap.setSpacing(14)

        self.weeks_list = QListWidget()
        self.weeks_list.setMinimumWidth(380)
        self.weeks_list.currentRowChanged.connect(self.on_weeks_list_selected)
        wrap.addWidget(self.weeks_list, 1)

        self.week_editor_card = GoalCard("Weekly Goal", WEEK_THEMES[0][0])
        self.wire_goal_card(self.week_editor_card)
        wrap.addWidget(self.week_editor_card, 3)

        self.tab_weeks.setLayout(wrap)

    def build_months_tab(self):
        wrap = QVBoxLayout()
        wrap.setContentsMargins(18, 18, 18, 18)
        wrap.setSpacing(10)

        top = QHBoxLayout()
        self.add_month_btn = QPushButton("Add Month (+4 weeks)")
        self.add_month_btn.clicked.connect(self.on_add_month)
        top.addWidget(self.add_month_btn)
        top.addStretch(1)
        wrap.addLayout(top)

        body = QHBoxLayout()
        body.setSpacing(14)

        self.months_list = QListWidget()
        self.months_list.setMinimumWidth(380)
        self.months_list.currentRowChanged.connect(self.on_months_list_selected)
        body.addWidget(self.months_list, 1)

        self.month_editor_card = GoalCard("Monthly Goal", WEEK_THEMES[0][1])
        self.wire_goal_card(self.month_editor_card)
        body.addWidget(self.month_editor_card, 3)

        wrap.addLayout(body)
        self.tab_months.setLayout(wrap)

    # -----------------------------
    # Refresh lists/dropdowns based on meta
    # -----------------------------
    def refresh_all_meta(self):
        # Re-read cycle meta (weeks may change after Add Month)
        self.cycle_start, self.weeks_total, self.months_total = get_cycle_meta(self.cycle_id)

        # Update label
        cycle_end = self.cycle_start + timedelta(days=self.weeks_total * 7 - 1)
        self.cycle_label.setText(
            f"{self.cycle_name}\n{self.cycle_start.isoformat()} → {cycle_end.isoformat()} "
            f"(Months: {self.months_total}, Weeks: {self.weeks_total})"
        )

        # Rebuild week dropdown
        self.week_combo.blockSignals(True)
        self.week_combo.clear()
        for w in range(1, self.weeks_total + 1):
            m = month_from_week(w)
            ws, we = week_range(self.cycle_start, w)
            self.week_combo.addItem(f"Month {m} · Week {w} ({ws.strftime('%m/%d')}–{we.strftime('%m/%d')})", w)
        self.week_combo.blockSignals(False)

        # Weeks list
        self.refresh_weeks_list()

        # Months list
        self.refresh_months_list()

        # Days view (scroll)
        self.refresh_days_scroll()

        # Keep selection sane
        self.selected_week = clamp(self.selected_week, 1, self.weeks_total)

    # -----------------------------
    # Locking rules
    # -----------------------------
    def is_week_locked(self, week_num: int) -> bool:
        current_week, _, _ = self.compute_current_week_day()
        if current_week <= 0:
            return False  # cycle not started; editable
        return week_num < current_week

    def is_day_locked(self, d: date) -> bool:
        # past days are locked; today and future editable
        return d < date.today()

    def apply_lock_state_to_goal_card(self, card: GoalCard, locked: bool):
        # Viewable but uneditable
        for w in (card.goal_title, card.goal_def, card.save_btn, card.done_checkbox,
                  card.add_action_btn, card.del_action_btn, card.actions_list):
            w.setEnabled(not locked)

    def apply_lock_state_to_current_views(self):
        # Flow weekly card locked if selected week is in the past
        locked_week = self.is_week_locked(self.selected_week)
        self.apply_lock_state_to_goal_card(self.weekly_card, locked_week)

        # Monthly locked if month is in the past
        sel_month = month_from_week(self.selected_week)
        current_week, _, _ = self.compute_current_week_day()
        current_month = month_from_week(current_week) if current_week > 0 else 1
        locked_month = sel_month < current_month
        self.apply_lock_state_to_goal_card(self.monthly_card, locked_month)

        # Week editor and month editor should lock based on whatever they’re showing
        # (we store their shown week/month in properties)
        if hasattr(self, "_weeks_editor_week"):
            self.apply_lock_state_to_goal_card(self.week_editor_card, self.is_week_locked(self._weeks_editor_week))
        if hasattr(self, "_months_editor_month"):
            cw, _, _ = self.compute_current_week_day()
            cm = month_from_week(cw) if cw > 0 else 1
            self.apply_lock_state_to_goal_card(self.month_editor_card, self._months_editor_month < cm)

    # -----------------------------
    # Week selection
    # -----------------------------
    def on_week_combo_changed(self, idx: int):
        week_num = self.week_combo.itemData(idx)
        if week_num:
            self.load_week(int(week_num))

    def load_week(self, week_num: int):
        self.selected_week = clamp(week_num, 1, self.weeks_total)

        # Apply per-week colors
        weekly_bg, monthly_bg, day_bg = WEEK_THEMES[(self.selected_week - 1) % len(WEEK_THEMES)]
        self.weekly_card.apply_theme(weekly_bg)
        self.monthly_card.apply_theme(monthly_bg)

        # Update flow day buttons to reflect selected week/day and color
        for dn, btn in enumerate(self.flow_day_buttons, start=1):
            btn.week_num = self.selected_week
            btn.day_num = dn
            btn.apply_theme(day_bg)
            self.update_day_button(btn)

        # Weekly header with dates
        ws, we = week_range(self.cycle_start, self.selected_week)
        self.weekly_card.set_header(f"Weekly Goal (Week {self.selected_week}: {ws.strftime('%m/%d')}–{we.strftime('%m/%d')})")

        # Monthly header with dates
        sel_month = month_from_week(self.selected_week)
        ms, me = month_range(self.cycle_start, sel_month)
        self.monthly_card.set_header(f"Monthly Goal (Month {sel_month}: {ms.strftime('%m/%d')}–{me.strftime('%m/%d')})")

        # Load goal data
        self.load_goal_into_card(self.weekly_card, scope="weekly", week=self.selected_week)
        self.load_goal_into_card(self.monthly_card, scope="monthly", month=sel_month)

        # Sync dropdown
        self.week_combo.blockSignals(True)
        self.week_combo.setCurrentIndex(self.selected_week - 1)
        self.week_combo.blockSignals(False)

        # Select in Weeks list
        self.weeks_list.blockSignals(True)
        self.weeks_list.setCurrentRow(self.selected_week - 1)
        self.weeks_list.blockSignals(False)

        # Select month in Months list
        self.months_list.blockSignals(True)
        self.months_list.setCurrentRow(sel_month - 1)
        self.months_list.blockSignals(False)

        # Load the week editor card too (keeps consistent)
        self.load_week_editor(self.selected_week)

        # Load month editor card too
        self.load_month_editor(sel_month)

        # Apply locking
        self.apply_lock_state_to_current_views()

    # -----------------------------
    # Days: click handling and day views
    # -----------------------------
    def update_day_button(self, btn: DayButton):
        # ensure row exists
        row = get_daily_goal(self.cycle_id, btn.week_num, btn.day_num)
        if not row:
            ensure_daily_rows(self.cycle_id, self.cycle_start, self.weeks_total)
            row = get_daily_goal(self.cycle_id, btn.week_num, btn.day_num)
        if not row:
            btn.setText("Missing")
            return

        daily_id, d_iso, text, status = row
        d = parse_iso(d_iso)

        set_label = "SET" if status in ("open", "accomplished", "failed") else "UNSET"
        mark = "✓" if status == "accomplished" else ("X" if status == "failed" else "")
        btn.set_display(fmt_date_short(d), f"Day {btn.day_num}", set_label, mark)

        # Past days are viewable but we give a visual hint by disabling hover style via enabled state:
        # (still clickable so user can view; we don't disable the button)
        # We'll keep it clickable to open read-only dialog.

    def on_day_clicked(self, btn: DayButton):
        # btn knows week_num/day_num
        row = get_daily_goal(self.cycle_id, btn.week_num, btn.day_num)
        if not row:
            ensure_daily_rows(self.cycle_id, self.cycle_start, self.weeks_total)
            row = get_daily_goal(self.cycle_id, btn.week_num, btn.day_num)
        if not row:
            QMessageBox.warning(self, "Missing Day Record", "Could not find/create daily record.")
            return

        daily_id, d_iso, text, status = row
        d = parse_iso(d_iso)

        read_only = self.is_day_locked(d)  # past days view-only
        title = f"Week {btn.week_num} Day {btn.day_num} ({d.strftime('%a %m/%d/%Y')})"

        dlg = DailyGoalDialog(self, title=title, existing_text=text, existing_status=status, read_only=read_only)
        dlg.exec_()
        if read_only:
            return
        if dlg.result() != QDialog.Accepted:
            return

        new_text, new_status = dlg.result_data()
        update_daily_goal(daily_id, new_text, new_status)

        # Refresh affected buttons
        # Flow button
        self.update_day_button(btn)
        # Also refresh days scroll so its buttons show status
        self.refresh_days_scroll()

    def refresh_days_scroll(self):
        # Days view: show week blocks for:
        # - weeks that exist (weeks_total)
        # - visually emphasize "so far" based on system current week (but still show future if added)
        # Requirement says: "show more days as weeks move on" -> so we show up to max(current_week, selected_week),
        # but also show any extra months/weeks the user added (weeks_total).
        cw, _, _ = self.compute_current_week_day()
        visible_weeks = max(1, min(self.weeks_total, max(cw if cw > 0 else 1, self.selected_week)))

        # Clear layout
        while self.days_scroll_layout.count():
            item = self.days_scroll_layout.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()

        # Build week sections
        for wnum in range(1, visible_weeks + 1):
            ws, we = week_range(self.cycle_start, wnum)
            header = QLabel(f"Week {wnum} ({ws.strftime('%m/%d')}–{we.strftime('%m/%d')})")
            header.setStyleSheet("font-weight: 900; font-size: 13px;")
            self.days_scroll_layout.addWidget(header)

            row = QHBoxLayout()
            weekly_bg, monthly_bg, day_bg = WEEK_THEMES[(wnum - 1) % len(WEEK_THEMES)]
            for dn in range(1, 8):
                b = DayButton(week_num=wnum, day_num=dn, bg=day_bg)
                b.clicked.connect(partial(self.on_day_clicked, b))
                self.update_day_button(b)
                row.addWidget(b)
            row.addStretch(1)

            row_wrap = QWidget()
            row_wrap.setLayout(row)
            self.days_scroll_layout.addWidget(row_wrap)

        self.days_scroll_layout.addStretch(1)

        self.days_header.setText(f"Days (showing Weeks 1–{visible_weeks})")

    # -----------------------------
    # Weeks tab
    # -----------------------------
    def refresh_weeks_list(self):
        self.weeks_list.blockSignals(True)
        self.weeks_list.clear()
        for w in range(1, self.weeks_total + 1):
            ws, we = week_range(self.cycle_start, w)
            g = get_goal(self.cycle_id, "weekly", week_number=w)
            title = (g[1] if g else "").strip()
            status = (g[3] if g else "open")
            mark = "✓" if status == "done" else ""
            lock = "[LOCKED]" if self.is_week_locked(w) else ""
            line = f"Week {w} ({ws.strftime('%m/%d')}–{we.strftime('%m/%d')}) {mark} {lock}".strip()
            if title:
                line += f"\n  {title}"
            self.weeks_list.addItem(QListWidgetItem(line))
        self.weeks_list.blockSignals(False)

    def on_weeks_list_selected(self, idx: int):
        if idx < 0:
            return
        week_num = idx + 1
        self.load_week(week_num)

    def load_week_editor(self, week_num: int):
        self._weeks_editor_week = week_num
        weekly_bg, _, _ = WEEK_THEMES[(week_num - 1) % len(WEEK_THEMES)]
        ws, we = week_range(self.cycle_start, week_num)
        self.week_editor_card.apply_theme(weekly_bg)
        self.week_editor_card.set_header(f"Weekly Goal (Week {week_num}: {ws.strftime('%m/%d')}–{we.strftime('%m/%d')})")
        self.load_goal_into_card(self.week_editor_card, scope="weekly", week=week_num)

    # -----------------------------
    # Months tab
    # -----------------------------
    def refresh_months_list(self):
        self.months_list.blockSignals(True)
        self.months_list.clear()
        cw, _, _ = self.compute_current_week_day()
        cm = month_from_week(cw) if cw > 0 else 1
        for m in range(1, self.months_total + 1):
            ms, me = month_range(self.cycle_start, m)
            g = get_goal(self.cycle_id, "monthly", month_number=m)
            title = (g[1] if g else "").strip()
            status = (g[3] if g else "open")
            mark = "✓" if status == "done" else ""
            lock = "[LOCKED]" if m < cm else ""
            line = f"Month {m} ({ms.strftime('%m/%d')}–{me.strftime('%m/%d')}) {mark} {lock}".strip()
            if title:
                line += f"\n  {title}"
            self.months_list.addItem(QListWidgetItem(line))
        self.months_list.blockSignals(False)

    def on_months_list_selected(self, idx: int):
        if idx < 0:
            return
        month_num = idx + 1
        # Jump to first week of that month
        target_week = 1 + (month_num - 1) * 4
        self.load_week(clamp(target_week, 1, self.weeks_total))

    def load_month_editor(self, month_num: int):
        self._months_editor_month = month_num
        # Use selected week's palette so it "matches the currently selected week"
        _, monthly_bg, _ = WEEK_THEMES[(self.selected_week - 1) % len(WEEK_THEMES)]
        ms, me = month_range(self.cycle_start, month_num)
        self.month_editor_card.apply_theme(monthly_bg)
        self.month_editor_card.set_header(f"Monthly Goal (Month {month_num}: {ms.strftime('%m/%d')}–{me.strftime('%m/%d')})")
        self.load_goal_into_card(self.month_editor_card, scope="monthly", month=month_num)

    def on_add_month(self):
        ok, err = add_month_to_cycle(self.cycle_id)
        if not ok:
            QMessageBox.warning(self, "Add Month Failed", err or "Unknown error")
            return

        # Refresh everything and keep selection stable
        prev_week = self.selected_week
        self.refresh_all_meta()
        self.load_week(prev_week)

        QMessageBox.information(self, "Month Added", "Added 1 month (+4 weeks).")

    # -----------------------------
    # Goal cards: shared logic
    # -----------------------------
    def wire_goal_card(self, card: GoalCard):
        card.save_btn.clicked.connect(partial(self.save_card, card))
        card.done_checkbox.stateChanged.connect(partial(self.toggle_done_card, card))
        card.add_action_btn.clicked.connect(partial(self.add_action_card, card))
        card.del_action_btn.clicked.connect(partial(self.delete_action_card, card))
        card.actions_list.itemChanged.connect(partial(self.on_action_item_changed, card))

    def load_goal_into_card(self, card: GoalCard, scope: str, week: int = None, month: int = None):
        row = get_goal(self.cycle_id, scope, week_number=week, month_number=month)
        if not row:
            card.goal_id = None
            card.goal_title.setText("")
            card.goal_def.setPlainText("")
            card.done_checkbox.setChecked(False)
            card.actions_list.clear()
            return

        goal_id, title, definition, status = row
        card.goal_id = goal_id

        card.goal_title.blockSignals(True)
        card.goal_def.blockSignals(True)
        card.done_checkbox.blockSignals(True)

        card.goal_title.setText(title)
        card.goal_def.setPlainText(definition)
        card.done_checkbox.setChecked(status == "done")

        card.goal_title.blockSignals(False)
        card.goal_def.blockSignals(False)
        card.done_checkbox.blockSignals(False)

        self.load_actions_into_card(card)

    def load_actions_into_card(self, card: GoalCard):
        card._updating_actions_ui = True
        card.actions_list.blockSignals(True)
        card.actions_list.clear()

        if not card.goal_id:
            card.actions_list.blockSignals(False)
            card._updating_actions_ui = False
            return

        for action_id, text, is_done in list_actions(card.goal_id):
            item = QListWidgetItem(text)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable | Qt.ItemIsEditable)
            item.setCheckState(Qt.Checked if is_done else Qt.Unchecked)
            item.setData(Qt.UserRole, action_id)
            card.actions_list.addItem(item)

        card.actions_list.blockSignals(False)
        card._updating_actions_ui = False

    def save_card(self, card: GoalCard):
        if not card.goal_id:
            return
        update_goal(card.goal_id, card.goal_title.text().strip(), card.goal_def.toPlainText().strip())
        self.refresh_weeks_list()
        self.refresh_months_list()
        self.status_left.setText("Saved.")

    def toggle_done_card(self, card: GoalCard):
        if not card.goal_id:
            return
        set_goal_done(card.goal_id, card.done_checkbox.isChecked())
        self.refresh_weeks_list()
        self.refresh_months_list()

    def add_action_card(self, card: GoalCard):
        if not card.goal_id:
            return
        text, ok = QInputDialog.getText(self, "Add Action", "Action text:")
        if not ok:
            return
        text = text.strip()
        if not text:
            return
        add_action(card.goal_id, text)
        self.load_actions_into_card(card)

    def delete_action_card(self, card: GoalCard):
        item = card.actions_list.currentItem()
        if not item:
            return
        action_id = item.data(Qt.UserRole)
        delete_action(action_id)
        self.load_actions_into_card(card)

    def on_action_item_changed(self, card: GoalCard, item: QListWidgetItem):
        if card._updating_actions_ui or not item:
            return
        action_id = item.data(Qt.UserRole)
        if action_id is None:
            return
        toggle_action_done(action_id, item.checkState() == Qt.Checked)
        txt = item.text().strip()
        if txt:
            update_action_text(action_id, txt)


def main():
    app = QApplication(sys.argv)
    win = MainWindow()
    win.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
