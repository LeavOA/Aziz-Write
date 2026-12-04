"""Tk UI for running the same microphone recording through several models."""
from difflib import SequenceMatcher
import logging
import re
import queue
import threading
import time

log = logging.getLogger("aziz-write")


def word_diff(reference, candidate):
    """Return display spans including deletions from the reference."""
    tokenize = re.compile(r"\w+|[^\w\s]|\s+").findall
    before, after = tokenize(reference), tokenize(candidate)
    for op, i, j, k, end in SequenceMatcher(None, before, after, autojunk=False).get_opcodes():
        if op in ("delete", "replace"):
            yield "removed", "".join(before[i:j])
        if op in ("insert", "replace"):
            yield "added", "".join(after[k:end])
        if op == "equal":
            yield "", "".join(after[k:end])


def compare_window(sd, np, sample_rate, transcribe, make_agent):
    import tkinter as tk
    from tkinter import messagebox, ttk
    from tkinter.scrolledtext import ScrolledText

    root = tk.Tk()
    root.title("Aziz!Write! — Compare speech models")
    root.geometry("1050x640")
    frame = ttk.Frame(root, padding=12)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text="Record once, then compare model/device pairs in order. Add one pair per line; missing models are downloaded.").pack(anchor="w")
    jobs = tk.Text(frame, height=4, width=50)
    jobs.insert("1.0", "base cpu\nsmall cpu\nlarge-v3-turbo cpu")
    jobs.pack(fill="x", pady=6)
    controls = ttk.Frame(frame)
    controls.pack(fill="x")
    status = tk.StringVar(value="Record a short message to begin.")
    ttk.Label(frame, textvariable=status, wraplength=960).pack(anchor="w", pady=6)
    diff_status = tk.StringVar(value="Click a transcript to compare that row against the other models.")
    diff_controls = ttk.Frame(frame)
    diff_controls.pack(fill="x", pady=(0, 4))
    ttk.Label(diff_controls, textvariable=diff_status, wraplength=900).pack(side="left")
    ttk.Button(diff_controls, text="Clear diff", command=lambda: set_reference(None)).pack(side="right")
    canvas = tk.Canvas(frame, highlightthickness=0)
    scrollbar = ttk.Scrollbar(frame, orient="horizontal", command=canvas.xview)
    scrollbar.pack(side="bottom", fill="x")
    canvas.pack(fill="both", expand=True)
    canvas.configure(xscrollcommand=scrollbar.set)
    columns = ttk.Frame(canvas)
    panel = canvas.create_window((0, 0), window=columns, anchor="nw")

    def resize(_event=None):
        width = max(canvas.winfo_width(), len(results) * 290)
        height = canvas.winfo_height()
        canvas.itemconfigure(panel, width=width, height=height)
        canvas.configure(scrollregion=(0, 0, width, height))

    canvas.bind("<Configure>", resize)
    messages = queue.Queue()
    stream = None
    recording = []
    audio = None
    busy = False

    def record():
        nonlocal stream, audio
        if stream is not None:
            current, stream = stream, None
            try:
                current.stop()
                audio = np.concatenate(recording)[:, 0] if recording else None
                status.set(f"Recorded {len(audio) / sample_rate:.1f} seconds." if audio is not None else "No audio captured.")
            except Exception as exc:
                log.exception("comparison microphone stop failed")
                audio = None
                status.set(f"Microphone error: {exc}")
            finally:
                current.close()
                record_button.configure(text="Record")
                run_button.configure(state="normal" if audio is not None and len(audio) >= sample_rate * .3 else "disabled")
            return
        recording.clear()
        audio = None
        run_button.configure(state="disabled")
        try:
            stream = sd.InputStream(samplerate=sample_rate, channels=1, dtype="float32",
                                    callback=lambda data, *_: recording.append(data.copy()))
            stream.start()
        except Exception as exc:
            log.exception("comparison microphone start failed")
            if stream is not None:
                stream.close()
                stream = None
            status.set(f"Microphone error: {exc}")
            return
        record_button.configure(text="Stop recording")
        status.set("Recording…")

    def worker(pairs, sample):
        agent = None
        agent_error = None
        try:
            try:
                _, agent = make_agent()
                problem = agent.check()
                if problem:
                    raise RuntimeError(problem)
                agent.start()
            except Exception as exc:
                log.exception("comparison cleanup setup failed")
                agent_error = str(exc)
            for index, (model, device) in enumerate(pairs):
                label = f"{model} / {device.upper()}"
                messages.put(("status", f"Running {label} ({index + 1}/{len(pairs)})…"))
                raw = cleaned = ""
                timings = ""
                raw_ok = cleaned_ok = False
                try:
                    raw, setup, inference = transcribe(model, device, sample)
                    timings = f"{device.upper()} · setup/download {setup:.2f}s · transcription {inference:.2f}s"
                    log.info("comparison %s: setup %.2fs; transcription %.2fs", label, setup, inference)
                except Exception as exc:
                    log.exception("comparison transcription failed: %s", label)
                    raw = f"Transcription failed: {exc}"
                    cleaned = "Skipped because transcription failed."
                else:
                    raw_ok = bool(raw)
                    if agent_error:
                        cleaned = f"Cleanup unavailable: {agent_error}"
                    elif not raw:
                        cleaned = "Skipped: no speech transcribed."
                    else:
                        started = time.monotonic()
                        try:
                            cleaned = agent.clean(raw)
                            cleaned_ok = True
                        except Exception as exc:
                            log.exception("comparison cleanup failed: %s", label)
                            cleaned = f"Cleanup failed: {exc}"
                        timings += f" · cleanup {time.monotonic() - started:.2f}s"
                messages.put(("result", index, raw, cleaned, timings, raw_ok, cleaned_ok))
        finally:
            try:
                if agent is not None:
                    agent.close()
            except Exception:
                log.exception("comparison agent shutdown failed")
            messages.put(("done",))

    results = []
    reference = None

    def set_reference(selection):
        nonlocal reference
        if selection is not None and (selection == reference or not results[selection[0]]["comparable"][selection[1]]):
            return
        reference = selection
        if reference is None:
            diff_status.set("Click a transcript to compare that row against the other models.")
        else:
            index, stage = reference
            row = ("Raw", "Cleaned")[stage]
            diff_status.set(f"{row} reference: {results[index]['label']} · Green: added · Red strike-through: removed")
        render()

    def render():
        for index, result in enumerate(results):
            for stage, field in enumerate(result["fields"]):
                text = result["text"][stage]
                spans = [("", text)]
                if reference and stage == reference[1] and result["comparable"][stage] and index != reference[0]:
                    spans = word_diff(results[reference[0]]["text"][stage], text)
                field.configure(state="normal", highlightbackground="#3874b9" if reference == (index, stage) else "#a0a0a0")
                field.delete("1.0", "end")
                for tag, value in spans:
                    field.insert("end", value, (tag,) if tag else ())
                field.configure(state="disabled")

    def run():
        nonlocal busy
        if audio is None or busy:
            return
        pairs = [line.split() for line in jobs.get("1.0", "end-1c").splitlines() if line.strip()]
        if not pairs or any(len(pair) != 2 or pair[1].lower() not in ("cpu", "cuda", "gpu") for pair in pairs):
            status.set("Enter one model and device per line, for example: small cpu or small cuda.")
            return
        pairs = [(model, "cpu" if device.lower() == "cpu" else "cuda") for model, device in pairs]
        if not messagebox.askokcancel("Compare speech models", "Run these models sequentially? Uncached models may download several GB. If an agent is selected, transcripts will be sent to it for cleanup.", parent=root):
            return
        for index in range(len(results)):
            columns.columnconfigure(index, weight=0, uniform="")
        for widget in columns.winfo_children():
            widget.destroy()
        results.clear()
        for index, (model, device) in enumerate(pairs):
            column = ttk.Frame(columns, padding=(5, 2))
            column.grid(row=0, column=index, sticky="nsew")
            columns.columnconfigure(index, weight=1, uniform="models")
            columns.rowconfigure(0, weight=1)
            column.columnconfigure(0, weight=1)
            column.rowconfigure((3, 5), weight=1, uniform="text")
            label = f"{model} / {device.upper()}"
            ttk.Label(column, text=label, wraplength=275).grid(row=0, column=0, sticky="w")
            timing = tk.StringVar(value="Waiting…")
            ttk.Label(column, textvariable=timing, wraplength=275).grid(row=1, column=0, sticky="w")
            fields = []
            for stage, title in enumerate(("Raw transcript", "After agent cleanup")):
                row = 2 + stage * 2
                ttk.Label(column, text=title).grid(row=row, column=0, sticky="w", pady=(8, 4))
                field = ScrolledText(column, wrap="word", width=25, height=4, state="disabled", highlightthickness=2)
                field.tag_configure("added", background="#d7f5d9", foreground="#165924")
                field.tag_configure("removed", background="#ffe0e0", foreground="#912620", overstrike=True)
                field.grid(row=row + 1, column=0, sticky="nsew")
                field.bind("<Button-1>", lambda _, i=index, s=stage: set_reference((i, s)))
                fields.append(field)
            results.append(dict(label=label, timing=timing, fields=fields, text=("", ""), comparable=(False, False)))
        set_reference(None)
        resize()
        canvas.xview_moveto(0)
        busy = True
        record_button.configure(state="disabled")
        run_button.configure(state="disabled")
        threading.Thread(target=worker, args=(pairs, audio), daemon=True).start()

    def poll():
        nonlocal busy
        while not messages.empty():
            kind, *data = messages.get_nowait()
            if kind == "status":
                status.set(data[0])
            elif kind == "result":
                index, raw, cleaned, times, raw_ok, cleaned_ok = data
                result = results[index]
                result["timing"].set(times or "Failed — see details below and in Open log")
                result["text"] = (raw, cleaned)
                result["comparable"] = (raw_ok, cleaned_ok)
                render()
            else:
                busy = False
                status.set("Comparison complete. Click any transcript to use it as the diff reference.")
                record_button.configure(state="normal")
                run_button.configure(state="normal")
        root.after(100, poll)

    def close():
        if busy:
            status.set("Wait for the comparison to finish before closing this window.")
            return
        if stream is not None:
            stream.close()
        root.destroy()

    record_button = ttk.Button(controls, text="Record", command=record)
    record_button.pack(side="left")
    run_button = ttk.Button(controls, text="Run comparison", command=run, state="disabled")
    run_button.pack(side="left", padx=6)
    root.protocol("WM_DELETE_WINDOW", close)
    root.after(100, poll)
    root.mainloop()
