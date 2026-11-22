"""Unified VBCCPAS desktop application with an integrated local web dashboard."""
import contextlib
import io
import os
import sqlite3
import sys
import threading
import webbrowser
import subprocess
try:
    from build_info import BUILD_COMMIT
except ImportError:
    BUILD_COMMIT = "development"
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import main as desktop
import problem_checker
import google_drive_backup as drive_backup


class UnifiedApp(desktop.App):
    def __init__(self, root):
        super().__init__(root)
        self.httpd = None
        self.server_thread = None
        self.passkey_setup_token = None
        self.root.protocol("WM_DELETE_WINDOW", self.close_application)

    def add_unified_controls(self):
        for key, label in (
            ("web_dashboard", "Web Dashboard"),
            ("maintenance", "Maintenance & Backups"),
        ):
            button = ttk.Button(
                self.sidebar, text=label,
                command=lambda selected=key: self.show_view(selected),
                style="Sidebar.TButton",
            )
            button.pack(before=self.sidebar_title, fill=tk.X, padx=12, pady=6)
            self.side_buttons[key] = button

    def try_login(self):
        super().try_login()
        if not hasattr(self, "user"):
            return
        self.start_local_server(show_errors=False)
        self.root.after(10000, self._maybe_run_scheduled_drive_backup)
        if self.passkey_setup_token:
            self.show_passkey_setup()

    def show_view(self, key):
        if key not in ("web_dashboard", "maintenance"):
            return super().show_view(key)
        self.clear_content()
        frame = tk.Frame(self.content, bg=self.colors["bg"])
        frame.pack(fill=tk.BOTH, expand=True)
        self.current_view = frame

        if key == "web_dashboard":
            tk.Label(frame, text="Web Dashboard", bg=self.colors["bg"],
                     fg="#f8fafc", font=("Segoe UI", 22, "bold")).pack(
                         anchor="w", padx=28, pady=(28, 8))
            tk.Label(
                frame,
                text="Your photography society dashboard runs locally and shares the same members, events and equipment records.",
                bg=self.colors["bg"], fg="#cbd5e1", font=("Segoe UI", 10),
                wraplength=760, justify="left",
            ).pack(anchor="w", padx=28, pady=(0, 20))
            self.server_status = tk.StringVar(
                value="Local web server: " + ("Running" if self.httpd else "Stopped")
            )
            tk.Label(
                frame, textvariable=self.server_status, bg=self.colors["panel"],
                fg="#e2e8f0", font=("Segoe UI", 12, "bold"), padx=18, pady=14,
            ).pack(fill=tk.X, padx=28, pady=8)
            ttk.Button(frame, text="Open Web Dashboard",
                       command=self.open_web_dashboard,
                       style="Rounded.TButton").pack(anchor="w", padx=28, pady=10)
            ttk.Button(frame, text="Start Local Server",
                       command=lambda: self.start_local_server(show_errors=True),
                       style="Rounded.TButton").pack(anchor="w", padx=28, pady=6)
            ttk.Button(frame, text="Stop Local Server",
                       command=self.stop_local_server,
                       style="Rounded.TButton").pack(anchor="w", padx=28, pady=6)
            tk.Label(
                frame, text="Security: local computer only • 127.0.0.1 • Port 8000",
                bg=self.colors["bg"], fg="#94a3b8", font=("Segoe UI", 9),
            ).pack(anchor="w", padx=28, pady=18)
            return

        tk.Label(frame, text="Maintenance & Backups", bg=self.colors["bg"],
                 fg="#f8fafc", font=("Segoe UI", 22, "bold")).pack(
                     anchor="w", padx=28, pady=(28, 8))
        tk.Label(
            frame, text="Keep the society studio running smoothly with safe checks and database backups.",
            bg=self.colors["bg"], fg="#cbd5e1", font=("Segoe UI", 10),
        ).pack(anchor="w", padx=28, pady=(0, 14))
        actions = tk.Frame(frame, bg=self.colors["bg"])
        actions.pack(fill=tk.X, padx=28, pady=8)
        ttk.Button(actions, text="Run Problem Checker",
                   command=self.run_problem_checker,
                   style="Rounded.TButton").pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(actions, text="Back Up Database",
                   command=self.backup_database,
                   style="Rounded.TButton").pack(side=tk.LEFT, padx=8)
        ttk.Button(actions, text="Check for Software Updates",
                   command=self.check_for_updates,
                   style="Rounded.TButton").pack(side=tk.LEFT, padx=8)
        ttk.Button(actions, text="Recover Passkey Setup",
                   command=self.recover_passkey_setup,
                   style="Rounded.TButton").pack(side=tk.LEFT, padx=8)
        drive_actions = tk.Frame(frame, bg=self.colors["bg"])
        drive_actions.pack(fill=tk.X, padx=28, pady=(4, 8))
        ttk.Button(drive_actions, text="Connect to Google Drive",
                   command=self.connect_google_drive,
                   style="Rounded.TButton").pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(drive_actions, text="Back Up to Google Drive",
                   command=self.backup_to_google_drive,
                   style="Rounded.TButton").pack(side=tk.LEFT, padx=8)
        ttk.Button(drive_actions, text="Export Recovery Key",
                   command=self.export_drive_recovery_key,
                   style="Rounded.TButton").pack(side=tk.LEFT, padx=8)
        ttk.Button(drive_actions, text="Restore Encrypted Backup",
                   command=self.restore_encrypted_backup,
                   style="Rounded.TButton").pack(side=tk.LEFT, padx=8)
        ttk.Button(drive_actions, text="Restore from Google Drive",
                   command=self.restore_from_google_drive,
                   style="Rounded.TButton").pack(side=tk.LEFT, padx=8)
        self.diagnostic_output = tk.Text(
            frame, height=22, wrap=tk.WORD, bg="#171719", fg="#f3eee6",
            insertbackground="white", font=("Consolas", 9), relief="flat",
        )
        self.diagnostic_output.pack(fill=tk.BOTH, expand=True, padx=28, pady=16)
        self.diagnostic_output.insert(
            "1.0",
            "Choose Run Problem Checker to inspect the application.\n"
            "The checker reads the database and does not repair or change records.\n",
        )
        self.diagnostic_output.configure(state=tk.DISABLED)

    def start_local_server(self, show_errors=True):
        if self.httpd:
            return True
        try:
            import server
            import passkey_auth
            passkey_auth.initialize(desktop.DB_PATH)
            configured = passkey_auth.configured(desktop.DB_PATH)
            httpd = server.ThreadingHTTPServer(
                ("127.0.0.1", server.PORT), server.Handler
            )
            httpd.daemon_threads = True
            self.httpd = httpd
            self.server_thread = threading.Thread(
                target=httpd.serve_forever, name="VBCCPAS-local-web-server",
                daemon=True,
            )
            self.server_thread.start()
            self.passkey_setup_token = (
                None if configured else passkey_auth.BOOTSTRAP_TOKEN
            )
            if hasattr(self, "server_status"):
                self.server_status.set("Local web server: Running")
            return True
        except OSError as exc:
            self.httpd = None
            if show_errors:
                messagebox.showerror(
                    "Web server could not start",
                    "Port 8000 may already be in use. Close another VBCCPAS "
                    "server window and try again.\n\n" + str(exc),
                    parent=self.root,
                )
            return False
        except Exception as exc:
            self.httpd = None
            if show_errors:
                messagebox.showerror("Web server error", str(exc), parent=self.root)
            return False

    def open_web_dashboard(self):
        if not self.start_local_server(show_errors=True):
            return
        import server
        webbrowser.open(server.EXPECTED_ORIGIN)
        if hasattr(self, "server_status"):
            self.server_status.set("Local web server: Running")

    def stop_local_server(self):
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.httpd = None
        if hasattr(self, "server_status"):
            self.server_status.set("Local web server: Stopped")

    def show_passkey_setup(self):
        token = self.passkey_setup_token
        self.passkey_setup_token = None
        if not token:
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("First-time Web Administrator Setup")
        dialog.transient(self.root)
        dialog.grab_set()
        dialog.geometry("590x250")
        dialog.resizable(False, False)
        ttk.Label(dialog, text="One-time passkey setup token",
                  font=("Segoe UI", 15, "bold")).pack(
                      anchor="w", padx=20, pady=(18, 8))
        ttk.Label(
            dialog,
            text="Keep this token private. Copy it into the setup screen in the "
                 "local web dashboard, then register your device passkey.",
            wraplength=540,
        ).pack(anchor="w", padx=20, pady=(0, 12))
        token_var = tk.StringVar(value=token)
        entry = ttk.Entry(dialog, textvariable=token_var, width=76)
        entry.pack(fill=tk.X, padx=20, pady=6)
        entry.configure(state="readonly")

        def copy_token():
            self.root.clipboard_clear()
            self.root.clipboard_append(token)
            messagebox.showinfo("Copied", "The one-time setup token was copied.",
                                parent=dialog)

        buttons = ttk.Frame(dialog)
        buttons.pack(anchor="e", padx=20, pady=16)
        ttk.Button(buttons, text="Copy Token", command=copy_token).pack(
            side=tk.LEFT, padx=5)
        ttk.Button(buttons, text="Close", command=dialog.destroy).pack(
            side=tk.LEFT, padx=5)

    def recover_passkey_setup(self):
        """Re-open first-time passkey enrollment after a verified local admin login."""
        import passkey_auth

        if not self.start_local_server(show_errors=True):
            return
        if not messagebox.askyesno(
            "Recover administrator passkey setup",
            "This will remove the saved passkey registration from this computer "
            "so you can register it again. Any currently working passkey will "
            "stop working. Your society records will not be changed.\n\n"
            "A database backup is required before continuing. Proceed?",
            parent=self.root,
        ):
            return
        if not self.backup_database():
            return
        try:
            # Stop the old handler before resetting registration state. This
            # ensures no browser request can race the reset or retain an old
            # in-memory WebAuthn transaction/session.
            self.stop_local_server()
            passkey_auth.reset_registration_state(desktop.DB_PATH)
            if passkey_auth.configured(desktop.DB_PATH):
                raise RuntimeError(
                    "The saved passkey record is still present after recovery. "
                    "No setup token was issued."
                )

            # Start a fresh local server after the reset. Its status endpoint
            # will now report configured=false, which makes the browser show
            # the registration form instead of the passkey sign-in button.
            if not self.start_local_server(show_errors=True):
                raise RuntimeError("The local web server could not be restarted.")
            if passkey_auth.configured(desktop.DB_PATH):
                raise RuntimeError("Passkey setup is still marked as configured.")

            self.passkey_setup_token = passkey_auth.BOOTSTRAP_TOKEN
            messagebox.showinfo(
                "Passkey setup is ready",
                "The previous passkey registration was safely cleared. "
                "Your society records were preserved and a database backup was saved.\n\n"
                "Copy the new one-time token, then use the newly opened local "
                "dashboard. It should display 'Set up your administrator passkey'.",
                parent=self.root,
            )
            self.show_passkey_setup()
            import server
            # A unique query string avoids reopening a cached login page.
            webbrowser.open(
                server.EXPECTED_ORIGIN + "/?passkey-setup=" + str(datetime.now().timestamp()),
                new=1,
            )
        except Exception as exc:
            messagebox.showerror(
                "Passkey recovery failed",
                "The passkey state could not be reset. Your database backup "
                "was retained.\n\n" + str(exc),
                parent=self.root,
            )

    def run_problem_checker(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            report = problem_checker.Report()
            problem_checker.check_dependencies(report)
            if not getattr(sys, "frozen", False):
                problem_checker.check_python_files(report)
                problem_checker.check_frontend(report)
            else:
                report.add("WARN", "Packaged build: source syntax checks run during build.")
            problem_checker.read_only_database(Path(desktop.DB_PATH), report)
            print("")
            print(f"Results: {report.passed} passed | "
                  f"{report.warnings} warning(s) | {report.failed} problem(s)")
            print("Database records were not changed.")
        self.diagnostic_output.configure(state=tk.NORMAL)
        self.diagnostic_output.delete("1.0", tk.END)
        self.diagnostic_output.insert("1.0", output.getvalue())
        self.diagnostic_output.configure(state=tk.DISABLED)

    def check_for_updates(self):
        """Launch the independent updater so it can replace the whole application."""
        if not getattr(sys, "frozen", False):
            messagebox.showinfo(
                "Software updates",
                "The standalone updater is available in the packaged Windows version.",
                parent=self.root,
            )
            return
        updater_exe = Path(sys.executable).resolve().with_name("VBCCPAS-Updater.exe")
        if not updater_exe.is_file():
            messagebox.showerror(
                "Standalone updater not found",
                "VBCCPAS-Updater.exe is missing. Install the latest complete release "
                "once to add the independent updater beside the application.",
                parent=self.root,
            )
            return
        try:
            flags = (
                getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            )
            subprocess.Popen(
                [
                    str(updater_exe),
                    "--target-exe", str(Path(sys.executable).resolve()),
                    "--process-id", str(os.getpid()),
                ],
                cwd=str(updater_exe.parent),
                close_fds=True,
                creationflags=flags,
            )
            # Keep the main application open while the updater checks for a
            # release and asks for confirmation. The installer requests a
            # normal close only after the user accepts the update.
        except Exception as exc:
            messagebox.showerror(
                "Could not start updater",
                "VBCCPAS Soft is still running. The separate updater could not be started.\n\n"
                + str(exc),
                parent=self.root,
            )


    def _drive_task_finished(self, success, title, message):
        def show_result():
            if success:
                messagebox.showinfo(title, message, parent=self.root)
            else:
                self.start_local_server(show_errors=False)
                messagebox.showerror(title, message, parent=self.root)
        self.root.after(0, show_result)


    def _drive_restore_finished(self, success, title, message):
        def show_result():
            if success:
                messagebox.showinfo(title, message, parent=self.root)
                self.close_application()
            else:
                try:
                    self.root.grab_release()
                except Exception:
                    pass
                self.start_local_server(show_errors=False)
                messagebox.showerror(title, message, parent=self.root)
        self.root.after(0, show_result)

    def connect_google_drive(self):
        """Configure the user's desktop OAuth file, then authorise in a worker."""
        client_file = drive_backup.credentials_path()
        if not client_file.is_file():
            selected = filedialog.askopenfilename(
                parent=self.root, title="Select Google OAuth desktop credentials",
                filetypes=[("Google OAuth JSON", "*.json"), ("All files", "*.*")],
            )
            if not selected:
                return
            try:
                drive_backup.store_oauth_client(selected)
            except Exception as exc:
                messagebox.showerror("Google Drive setup failed", str(exc), parent=self.root)
                return

        def worker():
            try:
                service, _ = drive_backup.drive_service()
                drive_backup._ensure_archive_folder(service)
                self._drive_task_finished(
                    True, "Google Drive connected",
                    "VBCCPAS Soft is authorised. Its private archive folder is ready. "
                    "Database backups will be encrypted before upload."
                )
                self.root.after(3000, self._maybe_run_scheduled_drive_backup)
            except Exception as exc:
                self._drive_task_finished(False, "Google Drive connection failed", str(exc))
        threading.Thread(target=worker, daemon=True).start()

    def backup_to_google_drive(self):
        """Create, verify, encrypt and upload a consistent SQLite backup."""
        if getattr(self, "_drive_restore_running", False):
            return
        if not os.path.isfile(desktop.DB_PATH):
            messagebox.showerror("Database not found",
                                 "The society database does not exist yet.",
                                 parent=self.root)
            return
        if not drive_backup.recovery_key_exported():
            messagebox.showwarning(
                "Export the recovery key first",
                "Before uploading, export the recovery key and keep it separately. "
                "This is necessary to restore encrypted archives if this Windows profile is lost.",
                parent=self.root,
            )
            return
        if getattr(self, "_drive_backup_running", False):
            return
        if not drive_backup.credentials_path().is_file():
            messagebox.showwarning(
                "Connect Google Drive first",
                "Choose Connect to Google Drive and complete Google's sign-in first.",
                parent=self.root,
            )
            return

        self._drive_backup_running = True

        def worker():
            backup_path = None
            try:
                local_dir = drive_backup.user_data_dir() / "LocalBackups"
                backup_path, report = drive_backup.create_backup(desktop.DB_PATH, local_dir)
                uploaded = drive_backup.upload_backup(backup_path, report)
                drive_backup.mark_scheduled_backup()
                self._drive_task_finished(
                    True, "Google Drive backup complete",
                    "Encrypted backup uploaded and size-verified.\n\n"
                    + uploaded["name"] + "\n"
                    + "Original database SHA-256: " + uploaded["sha256"]
                )
            except Exception as exc:
                self._drive_task_finished(False, "Google Drive backup failed", str(exc))
            finally:
                if backup_path:
                    Path(backup_path).unlink(missing_ok=True)
                self._drive_backup_running = False
        threading.Thread(target=worker, daemon=True).start()


    def export_drive_recovery_key(self):
        destination = filedialog.asksaveasfilename(
            parent=self.root, title="Save VBCCPAS backup recovery key",
            initialfile="VBCCPAS-Backup-Recovery-Key.txt",
            defaultextension=".txt",
            filetypes=[("Text files", "*.txt"), ("All files", "*.*")],
        )
        if not destination:
            return
        try:
            drive_backup.export_backup_recovery_key(destination)
            self.root.after(1000, self._maybe_run_scheduled_drive_backup)
            messagebox.showwarning(
                "Protect your recovery key",
                "The recovery key was saved. Keep it somewhere separate and secure, "
                "such as an encrypted removable drive or secure password vault. "
                "Anyone with this key and an archive can read the database. "
                "Do not email it or upload it beside the encrypted backups.",
                parent=self.root,
            )
        except Exception as exc:
            messagebox.showerror("Recovery key export failed", str(exc), parent=self.root)

    def restore_encrypted_backup(self):
        if getattr(self, "_drive_backup_running", False) or getattr(self, "_drive_restore_running", False):
            return
        archive = filedialog.askopenfilename(
            parent=self.root, title="Select a VBCCPAS encrypted backup",
            filetypes=[("VBCCPAS encrypted backups", "*.vbccpas.enc"),
                       ("All files", "*.*")],
        )
        if not archive:
            return
        recovery_file = None
        if messagebox.askyesno(
            "Use recovery key file?",
            "Do you want to select your separately saved recovery-key file? "
            "Choose No to use the key stored in this Windows account.",
            parent=self.root,
        ):
            recovery_file = filedialog.askopenfilename(
                parent=self.root, title="Select VBCCPAS recovery key",
                filetypes=[("VBCCPAS recovery key", "*.txt"), ("All files", "*.*")],
            )
            if not recovery_file:
                return
        if not messagebox.askyesno(
            "Confirm database restoration",
            "The current database will be replaced by the selected backup. "
            "A separate copy of the current database will be preserved first. "
            "Close other VBCCPAS windows before continuing. Proceed?",
            parent=self.root,
        ):
            return

        self.stop_local_server()
        self.root.grab_set()
        self._drive_restore_running = True

        def worker():
            try:
                result = drive_backup.restore_backup(
                    archive, desktop.DB_PATH, recovery_key_file=recovery_file
                )
                previous = result.get("previous_database_backup") or "No previous database existed."
                self._drive_restore_finished(
                    True, "Database restored",
                    "The encrypted backup passed authentication and SQLite integrity checks. "
                    "The previous database was preserved at:\n" + previous
                    + "\n\nClose and reopen VBCCPAS Soft to reload the restored records."
                )
            except Exception as exc:
                self._drive_restore_finished(False, "Database restoration failed", str(exc))
            finally:
                self._drive_restore_running = False
        threading.Thread(target=worker, daemon=True).start()


    def restore_from_google_drive(self):
        """List the user's Drive archives and restore a selected verified copy."""
        if getattr(self, "_drive_backup_running", False) or getattr(self, "_drive_restore_running", False):
            return
        def worker():
            try:
                backups = drive_backup.list_drive_backups()
                self.root.after(0, lambda: show_backup_picker(backups))
            except Exception as exc:
                self._drive_task_finished(False, "Could not list Google Drive backups", str(exc))

        def show_backup_picker(backups):
            if not backups:
                messagebox.showinfo("No backups found",
                                    "No VBCCPAS encrypted backups were found in the Drive archive folder.",
                                    parent=self.root)
                return
            dialog = tk.Toplevel(self.root)
            dialog.title("Restore from Google Drive")
            dialog.transient(self.root)
            dialog.geometry("700x390")
            ttk.Label(dialog, text="Select the backup to restore",
                      font=("Segoe UI", 13, "bold")).pack(anchor="w", padx=16, pady=12)
            listing = tk.Listbox(dialog, height=12, font=("Segoe UI", 9))
            listing.pack(fill=tk.BOTH, expand=True, padx=16, pady=8)
            for item in backups:
                listing.insert(tk.END, "{}    {} bytes    {}".format(
                    item.get("name", "Unnamed backup"),
                    item.get("size", "?"),
                    item.get("createdTime", ""),
                ))
            listing.selection_set(0)

            def restore_selected():
                selection = listing.curselection()
                if not selection:
                    messagebox.showwarning("Select a backup", "Choose a backup first.", parent=dialog)
                    return
                selected = backups[selection[0]]
                if not messagebox.askyesno(
                    "Confirm database restoration",
                    "Restore '{}' to this computer? The current database will first be preserved. "
                    "Close other VBCCPAS windows before continuing.".format(selected.get("name", "backup")),
                    parent=dialog,
                ):
                    return
                recovery_file = None
                if messagebox.askyesno(
                    "Use recovery key file?",
                    "Select your separately saved recovery-key file? Choose No to use the key "
                    "stored in this Windows account.",
                    parent=dialog,
                ):
                    recovery_file = filedialog.askopenfilename(
                        parent=dialog, title="Select VBCCPAS recovery key",
                        filetypes=[("VBCCPAS recovery key", "*.txt"), ("All files", "*.*")],
                    )
                    if not recovery_file:
                        return
                dialog.destroy()
                self.stop_local_server()
                self.root.grab_set()
                self._drive_restore_running = True

                def download_and_restore():
                    try:
                        archive_name = Path(selected.get("name", "")).name
                        if not archive_name.endswith(".vbccpas.enc"):
                            raise ValueError("The selected Drive item is not a VBCCPAS encrypted archive.")
                        local = drive_backup.user_data_dir() / "LocalBackups" / archive_name
                        drive_backup.download_drive_backup(selected["id"], local)
                        expected_size = int(selected.get("size", 0) or 0)
                        if expected_size and local.stat().st_size != expected_size:
                            raise IOError("Downloaded backup size does not match Google Drive metadata.")
                        result = drive_backup.restore_backup(
                            local, desktop.DB_PATH, recovery_key_file=recovery_file
                        )
                        previous = result.get("previous_database_backup") or "No previous database existed."
                        self._drive_restore_finished(
                            True, "Database restored",
                            "The downloaded archive passed authentication and SQLite integrity checks. "
                            "The previous database was preserved at:\n" + previous
                            + "\n\nClose and reopen VBCCPAS Soft to reload the restored records."
                        )
                    except Exception as exc:
                        self._drive_restore_finished(False, "Database restoration failed", str(exc))
                    finally:
                        self._drive_restore_running = False
                threading.Thread(target=download_and_restore, daemon=True).start()

            ttk.Button(dialog, text="Restore Selected Backup",
                       command=restore_selected).pack(anchor="e", padx=16, pady=12)

        threading.Thread(target=worker, daemon=True).start()


    def _maybe_run_scheduled_drive_backup(self):
        """Run at most one automatic encrypted backup per calendar day while logged in."""
        if getattr(self, "_drive_backup_running", False):
            return
        if (not drive_backup.credentials_path().is_file()
                or not drive_backup.recovery_key_exported()
                or not os.path.isfile(desktop.DB_PATH)):
            return
        try:
            keyring, *_ = drive_backup._load_google_dependencies()
            if not keyring.get_password(drive_backup.KEYRING_SERVICE, drive_backup.KEYRING_USER):
                return
            if not drive_backup.scheduled_backup_due():
                self.root.after(24 * 60 * 60 * 1000, self._maybe_run_scheduled_drive_backup)
                return
        except Exception:
            return

        self._drive_backup_running = True

        def worker():
            backup_path = None
            try:
                local_dir = drive_backup.user_data_dir() / "LocalBackups"
                backup_path, report = drive_backup.create_backup(desktop.DB_PATH, local_dir)
                uploaded = drive_backup.upload_backup(backup_path, report)
                drive_backup.mark_scheduled_backup()
                self._drive_task_finished(
                    True, "Automatic Google Drive backup complete",
                    "Today's encrypted database backup was uploaded and verified.\n\n"
                    + uploaded["name"]
                )
            except Exception as exc:
                self._drive_task_finished(
                    False, "Automatic Google Drive backup failed",
                    "The scheduled backup could not be completed. Your local database was not changed.\n\n"
                    + str(exc)
                )
            finally:
                if backup_path:
                    Path(backup_path).unlink(missing_ok=True)
                self._drive_backup_running = False
                try:
                    self.root.after(24 * 60 * 60 * 1000, self._maybe_run_scheduled_drive_backup)
                except Exception:
                    pass

        threading.Thread(target=worker, daemon=True).start()

    def backup_database(self):
        if not os.path.isfile(desktop.DB_PATH):
            messagebox.showerror("Database not found",
                                 "The society database does not exist yet.",
                                 parent=self.root)
            return False
        filename = "VBCCPAS_backup_" + datetime.now().strftime("%Y%m%d_%H%M%S") + ".db"
        destination = filedialog.asksaveasfilename(
            parent=self.root, title="Save secure database backup",
            initialfile=filename, defaultextension=".db",
            filetypes=[("SQLite database", "*.db"), ("All files", "*.*")],
        )
        if not destination:
            return False
        if os.path.abspath(destination) == os.path.abspath(desktop.DB_PATH):
            messagebox.showerror("Invalid destination",
                                 "Choose a different file from the active database.",
                                 parent=self.root)
            return False
        try:
            with sqlite3.connect(desktop.DB_PATH, timeout=10) as source:
                with sqlite3.connect(destination, timeout=10) as target:
                    source.backup(target)
            messagebox.showinfo(
                "Backup complete",
                "Database backup saved. Store it securely. It does not contain "
                "the device passkey's private key.",
                parent=self.root,
            )
            return True
        except (OSError, sqlite3.Error) as exc:
            messagebox.showerror("Backup failed", str(exc), parent=self.root)
            return False

    def close_application(self):
        if getattr(self, "_drive_backup_running", False) or getattr(self, "_drive_restore_running", False):
            messagebox.showwarning(
                "Database operation in progress",
                "Please wait until the Google Drive backup or database restoration finishes before closing VBCCPAS Soft.",
                parent=self.root,
            )
            return
        self.stop_local_server()
        self.root.destroy()


def main():
    captured = io.StringIO()
    with contextlib.redirect_stdout(captured):
        desktop.setup_database()
    root = tk.Tk()
    app = UnifiedApp(root)
    app.add_unified_controls()
    startup = captured.getvalue()
    marker = "VBCCPAS initial admin password (save it securely): "
    if marker in startup:
        password = startup.split(marker, 1)[1].strip().splitlines()[0]
        messagebox.showinfo(
            "First-time administrator account",
            "A new administrator account was created.\n\n"
            "Username: admin\nTemporary password: " + password + "\n\n"
            "Save it securely. You can change it in the Security section.",
            parent=root,
        )
    root.mainloop()


if __name__ == "__main__":
    main()
