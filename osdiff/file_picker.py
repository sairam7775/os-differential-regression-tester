"""Native local file selection for the loopback dashboard."""

import json
from pathlib import Path
import subprocess
import sys
import threading

# Only these fixed choices reach a native dialog. File contents stay in place.
_CHOICES = {
    "scenario-folder": ("Choose a folder with Excel or JSON scenarios", ()),
    "scenarios": ("Choose Excel or JSON scenarios", (".xlsx", ".json")),
    "manifest": ("Choose a design manifest", (".json",)),
    "png": ("Choose a Figma export", (".png",)),
    "folder": ("Choose the folder containing Figma PNGs", ()),
    "apk": ("Choose an Android APK", (".apk",)),
    "app": ("Choose a Simulator app", (".app",)),
}
_dialog = threading.Lock()

_MAC_PICKER = """
function run(args) {
    const app = Application.currentApplication();
    app.includeStandardAdditions = true;
    const options = {withPrompt: args[0], multipleSelectionsAllowed: args[1] === "scenarios"};
    try {
        app.activate();
        let result;
        if (args[1] === "folder" || args[1] === "scenario-folder") {
            result = app.chooseFolder(options);
        } else {
            options.ofType = args.slice(2);
            result = app.chooseFile(options);
        }
        const paths = Array.isArray(result) ? result : [result];
        return JSON.stringify(paths.map(path => path.toString()));
    } catch (error) {
        if (error.errorNumber === -128) return "[]";
        throw error;
    }
}
"""


def _tk_picker(kind):
    # Run Tk on a child process's main thread, outside the HTTP worker.
    import tkinter
    from tkinter import filedialog

    title, suffixes = _CHOICES[kind]
    window = tkinter.Tk()
    window.withdraw()
    try:
        if kind in {"folder", "scenario-folder", "app"}:
            folder = filedialog.askdirectory(parent=window, title=title, mustexist=True)
            return [folder] if folder else []
        selected = filedialog.askopenfilename(
            parent=window, title=title, multiple=kind == "scenarios",
            filetypes=[(title, tuple("*" + suffix for suffix in suffixes)), ("All files", "*")],
        )
        if not selected:
            return []
        return [selected] if isinstance(selected, str) else list(selected)
    finally:
        window.destroy()


def choose_paths(kind, root):
    if not isinstance(kind, str) or kind not in _CHOICES:
        raise ValueError("Choose a supported input type.")
    title, suffixes = _CHOICES[kind]
    if not _dialog.acquire(blocking=False):
        raise ValueError("Finish the open file selection first.")
    try:
        if sys.platform == "darwin":
            command = ["/usr/bin/osascript", "-l", "JavaScript", "-e", _MAC_PICKER,
                       title, kind, *(suffix[1:] for suffix in suffixes)]
        else:
            command = [sys.executable, str(Path(__file__).resolve()), kind]
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", check=True)
        paths = json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise ValueError("Could not open the local chooser. Paste the path or select a project scenario.") from exc
    finally:
        _dialog.release()
    selected = []
    for value in paths:
        path = Path(value)
        if not path.is_absolute() or any(c in value for c in "\r\n"):
            raise ValueError("Choose a local path without line breaks.")
        if suffixes and path.suffix.lower() not in suffixes:
            raise ValueError("Choose a file ending in " + " or ".join(suffixes) + ".")
        if not (path.is_dir() if kind in {"folder", "scenario-folder", "app"} else path.is_file()):
            raise ValueError("The selection is unavailable. Choose it again.")
        selected.append(path.relative_to(root).as_posix() if path.is_relative_to(root) else str(path))
    return list(dict.fromkeys(selected))


if __name__ == "__main__":
    print(json.dumps(_tk_picker(sys.argv[1])))
