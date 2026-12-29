#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Простейшая stop motion студия на tkinter + OpenCV."""

import os
import platform
import sys
import time
import threading

import tkinter as tk
from tkinter import ttk, filedialog

import cv2
from PIL import Image, ImageTk

# Размер области предпросмотра
PREVIEW_W, PREVIEW_H = 640, 480

# На Windows бэкенд MSMF часто подвешивает cap.read(), поэтому DirectShow
BACKEND = cv2.CAP_DSHOW if sys.platform == "win32" else 0


def list_cameras():
    """Возвращает список пар (индекс_в_opencv, название_камеры)."""
    system = platform.system()

    # --- Windows: имена через DirectShow (нужен пакет pygrabber) ---
    if system == "Windows":
        try:
            from pygrabber.dshow_graph import FilterGraph
            names = FilterGraph().get_input_devices()
            return [(i, n.strip() or f"Камера {i}")
                    for i, n in enumerate(names)]
        except Exception:
            return [(i, f"Камера {i}") for i in range(5)]

    # --- Linux: имена из sysfs ---
    if system == "Linux":
        base = "/sys/class/video4linux"
        try:
            devices = []
            for dev in sorted(os.listdir(base)):
                num = int(dev.replace("video", ""))
                try:
                    with open(os.path.join(base, dev, "name"),
                              encoding="utf-8") as f:
                        name = f.read().strip()
                except OSError:
                    name = f"Камера {num}"
                devices.append((num, name))
            if devices:
                return devices
        except OSError:
            pass
        return [(i, f"Камера {i}") for i in range(5)]

    # --- macOS: имена через AVFoundation (нужен пакет pyobjc) ---
    if system == "Darwin":
        try:
            from AVFoundation import AVCaptureDevice, AVMediaTypeVideo
            devices = AVCaptureDevice.devicesWithMediaType_(AVMediaTypeVideo)
            return [(i, str(d.localizedName()))
                    for i, d in enumerate(devices)]
        except Exception:
            return [(i, f"Камера {i}") for i in range(5)]

    return [(i, f"Камера {i}") for i in range(5)]


def frame_to_photo(frame):
    """numpy-кадр (BGR) -> ImageTk.PhotoImage с масштабированием."""
    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    if rgb.shape[1] != PREVIEW_W or rgb.shape[0] != PREVIEW_H:
        rgb = cv2.resize(rgb, (PREVIEW_W, PREVIEW_H))
    return ImageTk.PhotoImage(Image.fromarray(rgb))


class CameraWorker(threading.Thread):
    """Читает кадры с камеры в отдельном потоке.

    cap.read() может блокироваться на несколько секунд, поэтому его нельзя
    вызывать из главного потока tkinter — иначе окно «висит».
    """

    def __init__(self, index, resolution):
        super().__init__(daemon=True)
        self.lock = threading.Lock()
        self.running = True
        self.wanted_index = index
        self.wanted_res = resolution
        self.cap = None
        self.current = None
        self.frame = None

    def run(self):
        self._open(self.wanted_index, self.wanted_res)
        while self.running:
            with self.lock:
                idx, res = self.wanted_index, self.wanted_res
            if self.current != (idx, res):
                self._open(idx, res)

            if self.cap and self.cap.isOpened():
                ok, frame = self.cap.read()
                if ok:
                    with self.lock:
                        self.frame = frame
            else:
                time.sleep(0.05)

    def _open(self, index, res):
        if self.cap:
            self.cap.release()
        cap = cv2.VideoCapture(index, BACKEND)
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, res[0])
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, res[1])
        self.cap = cap
        self.current = (index, res)
        with self.lock:
            self.frame = None

    # ---- управление из GUI-потока ----

    def set_camera(self, index, resolution):
        with self.lock:
            self.wanted_index = index
            self.wanted_res = resolution

    def latest(self):
        with self.lock:
            return None if self.frame is None else self.frame.copy()

    def stop(self):
        self.running = False
        if self.cap:
            self.cap.release()


class StopMotionApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("InkMurino Tk Edition")
        self.minsize(PREVIEW_W + 340, PREVIEW_H + 140)
        self.protocol("WM_DELETE_WINDOW", self.on_close)

        self.frames = []          # список кадров (numpy BGR)
        self.playing = False
        self.play_index = 0
        self.showing_camera = True
        self.tick_id = None
        self.last_tick = time.monotonic()
        self.acc = 0.0
        self.worker = None
        self._photo = None        # держим ссылку, иначе Tk удалит картинку

        main = ttk.Frame(self)
        main.pack(fill="both", expand=True, padx=6, pady=6)

        # --- левая часть: предпросмотр + кнопки ---
        left = ttk.Frame(main)
        left.pack(side="left", fill="both", expand=True)

        self.preview = tk.Label(left, bg="#202020",
                                width=PREVIEW_W // 4, height=PREVIEW_H // 16)
        self.preview.pack(fill="both", expand=True, pady=(0, 4))

        controls = ttk.Frame(left)
        controls.pack(fill="x", pady=2)

        # выбор камеры
        ttk.Label(controls, text="Камера:").pack(side="left")
        self.cam_combo = ttk.Combobox(controls, state="readonly", width=28)
        self.cam_combo.pack(side="left", padx=(2, 4))
        self.cam_names = {}       # позиция в списке -> индекс для OpenCV
        self.cam_combo.bind("<<ComboboxSelected>>", self.on_cam_changed)

        refresh_btn = ttk.Button(controls, text="Обновить",
                                 command=self.on_refresh_cams, width=9)
        refresh_btn.pack(side="left", padx=(0, 8))

        # разрешение
        ttk.Label(controls, text="Разрешение:").pack(side="left")
        self.res_combo = ttk.Combobox(controls, state="readonly", width=9)
        self.res_combo["values"] = ["320x240", "640x480", "800x600", "1280x720"]
        self.res_combo.current(1)
        self.res_combo.pack(side="left", padx=(2, 8))
        self.res_combo.bind("<<ComboboxSelected>>", self.on_res_changed)

        # частота кадров
        ttk.Label(controls, text="Кадр/с:").pack(side="left")
        self.fps_spin = ttk.Spinbox(controls, from_=1, to=60, width=4)
        self.fps_spin.set(12)
        self.fps_spin.pack(side="left", padx=(2, 0))

        buttons = ttk.Frame(left)
        buttons.pack(fill="x", pady=4)

        ttk.Button(buttons, text="📷 Снимок",
                   command=self.on_shutter).pack(side="left", padx=(0, 4))

        self.view_btn = ttk.Button(buttons, text="Показать кадр",
                                   command=self.on_toggle_view)
        self.view_btn.pack(side="left", padx=(0, 4))

        self.play_btn = ttk.Button(buttons, text="▶", width=4,
                                   command=self.on_play)
        self.play_btn.pack(side="left", padx=(0, 4))

        ttk.Button(buttons, text="Экспорт в AVI",
                   command=self.on_export).pack(side="left")

        # --- правая часть: список кадров ---
        right = ttk.Frame(main)
        right.pack(side="right", fill="y")

        ttk.Label(right, text="Кадры:").pack(anchor="w", pady=(0, 2))
        list_wrap = ttk.Frame(right)
        list_wrap.pack(fill="both", expand=True)

        self.store = None  # заполняется ниже
        self.tree = ttk.Treeview(list_wrap, columns=("n",), show="headings",
                                 selectmode="browse")
        self.tree.heading("n", text="Кадр")
        self.tree.column("n", width=70, anchor="center", stretch=False)
        self.tree.bind("<<TreeviewSelect>>", self.on_frame_selected)
        self.tree.pack(side="left", fill="both", expand=True)

        scroll = ttk.Scrollbar(list_wrap, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")

        ttk.Button(right, text="Удалить кадр",
                   command=self.on_delete_frame).pack(fill="x", pady=(4, 0))

        self.fill_camera_list()

        # камера живёт в отдельном потоке
        self.worker = CameraWorker(self.cam_combo_index(),
                                   self.current_resolution())
        self.worker.start()

        # главный цикл обновления: tkinter небезопасен для потоков,
        # поэтому кадры из worker-потока забираем отсюда, из main-потока
        self.tick_id = self.after(33, self.tick)

    # ---------- список камер ----------

    def fill_camera_list(self):
        """Заполняет комбобокс реальными названиями камер."""
        cameras = list_cameras()
        self.cam_names.clear()
        values = []
        for pos, (idx, name) in enumerate(cameras):
            values.append(name)
            self.cam_names[pos] = idx
        self.cam_combo["values"] = values
        if values:
            self.cam_combo.current(0)

    def cam_combo_index(self):
        """Индекс устройства для OpenCV по выбранной позиции."""
        return self.cam_names.get(self.cam_combo.current(), 0)

    def on_refresh_cams(self):
        self.fill_camera_list()
        if self.worker:
            self.worker.set_camera(self.cam_combo_index(),
                                   self.current_resolution())

    # ---------- камера и живой предпросмотр ----------

    def current_resolution(self):
        w, h = (self.res_combo.get() or "640x480").split("x")
        return int(w), int(h)

    def on_cam_changed(self, event=None):
        if self.worker:
            self.worker.set_camera(self.cam_combo_index(),
                                   self.current_resolution())

    on_res_changed = on_cam_changed

    def tick(self):
        """Живой предпросмотр (и кадры анимации при плее)."""
        now = time.monotonic()
        dt = now - self.last_tick
        self.last_tick = now

        if self.playing:
            self.play_tick(dt)
        elif self.showing_camera and self.worker:
            frame = self.worker.latest()
            if frame is not None:
                self.update_preview(frame)

        self.tick_id = self.after(33, self.tick)

    def update_preview(self, frame):
        photo = frame_to_photo(frame)
        self._photo = photo
        self.preview.configure(image=photo, width=PREVIEW_W // 4,
                               height=PREVIEW_H // 16)

    # ---------- кадры ----------

    def on_shutter(self):
        if self.worker is None:
            return
        frame = self.worker.latest()
        if frame is not None:
            self.frames.append(frame)
            self.tree.insert("", "end", values=(len(self.frames),))
            child = self.tree.get_children()[-1]
            self.tree.selection_set(child)
            self.tree.see(child)

    def selected_index(self):
        sel = self.tree.selection()
        if not sel:
            return None
        return int(self.tree.item(sel[0], "values")[0]) - 1

    def on_frame_selected(self, event=None):
        if self.showing_camera:
            return
        idx = self.selected_index()
        if idx is not None and 0 <= idx < len(self.frames):
            self.update_preview(self.frames[idx])

    def on_delete_frame(self):
        idx = self.selected_index()
        if idx is None:
            return
        del self.frames[idx]
        self.tree.delete(self.tree.selection()[0])
        # перенумеровать список
        for i, child in enumerate(self.tree.get_children()):
            self.tree.set(child, "n", i + 1)
        if self.showing_camera:
            return
        if self.frames:
            pos = min(idx, len(self.frames) - 1)
            self.update_preview(self.frames[pos])

    def on_toggle_view(self):
        self.showing_camera = not self.showing_camera
        self.view_btn.configure(
            text="Показать камеру" if not self.showing_camera
            else "Показать кадр")
        if not self.showing_camera:
            idx = self.selected_index()
            if idx is not None and 0 <= idx < len(self.frames):
                self.update_preview(self.frames[idx])

    # ---------- плей ----------

    def on_play(self):
        if not self.frames:
            return
        self.playing = not self.playing
        self.play_index = 0
        self.acc = 0.0
        self.last_tick = time.monotonic()
        self.play_btn.configure(text="⏹" if self.playing else "▶")

    def play_tick(self, dt):
        """Продвигает анимацию на столько кадров, сколько «прошло» времени."""
        step = 1.0 / float(self.fps_spin.get())   # длительность одного кадра
        self.acc += dt
        while self.acc >= step:
            self.acc -= step
            self.play_index = (self.play_index + 1) % len(self.frames)
        self.update_preview(self.frames[self.play_index])

    # ---------- экспорт ----------

    def on_export(self):
        if not self.frames:
            return
        path = filedialog.asksaveasfilename(
            parent=self,
            title="Рендер анимации в InkMurino Tk Edition",
            defaultextension=".avi",
            initialfile=f"inkmurino_tk_{time.strftime('%H%M%S')}.avi",
            filetypes=[("AVI видео", "*.avi"), ("Все файлы", "*.*")],
        )
        if not path:
            return
        if not path.lower().endswith(".avi"):
            path += ".avi"
        self._write_avi(path)

    def _write_avi(self, name):
        w, h = self.frames[0].shape[1], self.frames[0].shape[0]
        writer = cv2.VideoWriter(
            name,
            cv2.VideoWriter_fourcc(*"MJPG"),
            float(self.fps_spin.get()),
            (w, h),
        )
        for f in self.frames:
            writer.write(f)
        writer.release()

    # ---------- завершение ----------

    def on_close(self):
        if self.tick_id:
            self.after_cancel(self.tick_id)
        if self.worker:
            self.worker.stop()
        self.destroy()


if __name__ == "__main__":
    StopMotionApp().mainloop()
