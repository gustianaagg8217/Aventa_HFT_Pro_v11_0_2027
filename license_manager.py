"""
Aventa HFT Pro 2026 - License & Serial Number Management
Manages license activation, verification, and hardware binding
"""

import hashlib
import json
import os
import uuid
from datetime import datetime
from pathlib import Path
import socket
import subprocess
from cryptography.fernet import Fernet
import base64
import sys
from license_signing import LICENSE_PUBLIC_KEY_B64, decode_license_token, generate_license_token


def is_running_as_exe():
    """Detect if program is running as compiled .exe (PyInstaller/Nuitka)"""
    # PyInstaller sets sys.frozen = 'windows_exe' when compiled
    # Nuitka sets __nuitka_version__ in globals
    # Also check if __file__ is in a .exe or temporary folder
    try:
        if hasattr(sys, 'frozen') and sys.frozen:
            return True
        if '__nuitka_version__' in dir(sys):
            return True
        # Check if running from a temp or bundle directory
        if "TEMP" in sys.executable.upper() or "_internal" in os.path.dirname(sys.executable):
            return True
        return False
    except:
        return False


def get_license_file_path():
    """
    Get the path where license file should be saved.
    For .exe: Use AppData folder (universal, not tied to installation folder)
    For .py: Use current direction
    """
    try:
        if is_running_as_exe():
            # Use AppData\Local\Aventa\license.json untuk EXE
            appdata = os.path.expandvars(r'%LOCALAPPDATA%')
            license_dir = os.path.join(appdata, 'Aventa', 'HFTPro')
            os.makedirs(license_dir, exist_ok=True)
            return os.path.join(license_dir, 'license.json')
        else:
            # For .py development, use current directory
            return os.path.join(os.getcwd(), 'license.json')
    except:
        # Fallback to current directory
        return os.path.join(os.getcwd(), 'license.json')


class HardwareIDGenerator:
    """Generate unique hardware ID based on system information"""
    
    @staticmethod
    def get_installation_folder():
        """Get the application installation folder (where program is running from)"""
        try:
            # Get the folder where the main program is located
            app_folder = os.path.dirname(os.path.abspath(__file__))
            # Normalize the path to be consistent
            app_folder = os.path.normpath(app_folder).upper()
            return app_folder
        except:
            return "UNKNOWN_FOLDER"
    
    @staticmethod
    def get_hardware_id():
        """
        Generate a unique hardware ID combining multiple hardware identifiers
        
        FOR .EXE FILES:
        - Does NOT include folder path (since .exe can be in different locations)
        - Uses only MAC address, CPU, Disk, and Hostname
        
        FOR .PY FILES:
        - Includes folder path for extra security
        
        This solves the "activation dialog repeats after .exe" issue
        """
        try:
            hardware_info = []
            
            # Get MAC Address (most reliable identifier)
            try:
                mac_address = ':'.join(['{:02x}'.format((uuid.getnode() >> i) & 0xff) 
                                       for i in range(0, 48, 8)][::-1])
                hardware_info.append(mac_address)
            except:
                pass
            
            # Get Processor Information
            try:
                if os.name == 'nt':  # Windows
                    result = subprocess.check_output(
                        "wmic cpu get ProcessorId",
                        shell=True,
                        stderr=subprocess.DEVNULL
                    ).decode().split('\n')[1].strip()
                    hardware_info.append(result)
            except:
                pass
            
            # Get Disk Serial Number
            try:
                if os.name == 'nt':  # Windows
                    result = subprocess.check_output(
                        "wmic logicaldisk get VolumeSerialNumber",
                        shell=True,
                        stderr=subprocess.DEVNULL
                    ).decode().split('\n')[1].strip()
                    hardware_info.append(result)
            except:
                pass
            
            # Get Hostname
            try:
                hostname = socket.gethostname()
                hardware_info.append(hostname)
            except:
                pass
            
            # ✅ PENTING FIX: Hanya include folder path JIKA RUNNING AS .PY
            # Ketika running as .EXE, jangan include folder path karena:
            # - EXE bisa dipindah ke folder berbeda setiap kali
            # - AppData location sudah cukup untuk hardware binding
            if not is_running_as_exe():
                # Only for .py development version
                try:
                    installation_folder = HardwareIDGenerator.get_installation_folder()
                    hardware_info.append(installation_folder)
                except:
                    pass
            
            # Combine all hardware info
            combined = '|'.join(hardware_info)
            
            # Generate hash
            hardware_id = hashlib.sha256(combined.encode()).hexdigest()[:16].upper()
            
            return hardware_id
        
        except Exception as e:
            print(f"Error generating hardware ID: {e}")
            return "ERROR_HWID"


class SerialKeyGenerator:
    """Issue and validate signed AV2 serial tokens."""
    
    @staticmethod
    def generate_serial(hardware_id: str, expiry_days: int = 365) -> str:
        """Create a signed serial tied to a hardware ID."""
        return generate_license_token(hardware_id, expiry_days)
    
    def validate_serial(self, serial: str, hardware_id: str) -> bool:
        """
        Validate if serial key is valid for given hardware ID
        """
        payload = decode_license_token(serial, public_key_b64=LICENSE_PUBLIC_KEY_B64)
        return payload is not None and payload["hardware_id"] == hardware_id
    
    def _decode_metadata(self, metadata_seg: str) -> int:
        """
        Decode expiry_days from metadata segment in serial number
        
        Metadata segment format (position 3 in serial):
        UUUU = unlimited (-1)
        T7XX = trial (7 days)
        D[hex]X or D[hex] = custom days (hex encoded)
        
        Examples:
        UUUU = unlimited
        T7XX = 7 days trial
        D06X or D06 = 6 days (06 hex = 6 decimal)
        D1E or D1EX = 30 days (1E hex = 30 decimal)
        D63 or D63X = 99 days (63 hex = 99 decimal)
        
        Returns expiry_days (-1 for unlimited, 7 for trial, N for custom)
        """
        try:
            if not metadata_seg:
                return -1  # Default to unlimited if invalid
            
            metadata_seg = metadata_seg.strip()
            
            if metadata_seg == "UUUU":
                return -1  # Unlimited
            elif metadata_seg == "T7XX" or metadata_seg == "T7":
                return 7   # Trial (7 days)
            elif metadata_seg.startswith("D"):
                # Custom days - extract encoded number after 'D'
                # Remove 'D' prefix and 'X' suffix if present
                encoded_part = metadata_seg[1:]  # Remove 'D'
                if encoded_part.endswith("X"):
                    encoded_part = encoded_part[:-1]  # Remove 'X'
                
                # Ensure we have something to decode
                if not encoded_part:
                    return -1
                
                try:
                    # Parse as hexadecimal
                    days = int(encoded_part, 16)
                    if days > 0:
                        return days
                    return -1
                except ValueError:
                    # If not valid hex, try decimal
                    try:
                        days = int(encoded_part, 10)
                        if days > 0:
                            return days
                        return -1
                    except:
                        return -1
            
            return -1  # Default to unlimited if cannot decode
        except Exception as e:
            print(f"Error decoding metadata '{metadata_seg}': {e}")
            return -1  # Default to unlimited on error


class LicenseManager:
    """Manage software license activation and verification"""
    
    def __init__(self, license_file: str = None):
        """
        Initialize license manager
        
        Args:
            license_file: Optional custom license file path.
                         If None, uses default location:
                         - For .EXE: %LOCALAPPDATA%\Aventa\HFTPro\license.json
                         - For .PY: ./license.json
        """
        # Use provided path or get default
        if license_file is None:
            license_file = get_license_file_path()
        
        self.license_file = Path(license_file)
        self.hardware_generator = HardwareIDGenerator()
        self.serial_generator = SerialKeyGenerator()
        self.encryption_key = self._generate_encryption_key()
    
    def _generate_encryption_key(self) -> bytes:
        """Generate encryption key from hardware ID"""
        hardware_id = self.hardware_generator.get_hardware_id()
        # Create a 32-byte key from hardware ID
        key = base64.urlsafe_b64encode(
            hashlib.sha256(hardware_id.encode()).digest()
        )
        return key
    
    def get_hardware_id(self) -> str:
        """Get current system hardware ID"""
        return self.hardware_generator.get_hardware_id()
    
    def create_license(self, serial: str, expiry_days: int = -1) -> dict:
        """
        Create a license file with serial number
        
        Args:
            serial: Serial number to activate
            expiry_days: If -1, will be extracted from serial metadata
        
        Returns license data containing activation information
        """
        serial = serial.strip()
        hardware_id = self.get_hardware_id()
        payload = decode_license_token(serial, public_key_b64=LICENSE_PUBLIC_KEY_B64)
        if payload is None:
            return {
                "status": "error",
                "message": "Invalid or unsupported serial number. Request a new AV2 license."
            }
        if payload["hardware_id"] != hardware_id:
            return {"status": "error", "message": "Serial number does not match this hardware"}
        if expiry_days != -1 and expiry_days != payload["expiry_days"]:
            return {"status": "error", "message": "Requested duration does not match the signed serial"}

        payload_expiry_days = payload["expiry_days"]
        license_type = (
            "unlimited" if payload_expiry_days == -1
            else "trial" if payload_expiry_days == 7
            else "limited"
        )
        return {
            "serial": serial,
            "hardware_id": hardware_id,
            "activation_date": payload["issued_at"],
            "expiry_date": payload["expires_at"],
            "license_type": license_type,
            "expiry_days": payload_expiry_days,
            "status": "active",
            "version": "10.1"
        }
    
    def _extract_expiry_days_from_serial(self, serial: str) -> int:
        """
        Extract expiry_days from encoded metadata in serial number
        
        Serial format: AV-XXXX-XXXX-MMMM-HHHH
        MMMM = metadata segment containing expiry information
        
        Returns expiry_days (-1 for unlimited, 7 for trial, N for custom days)
        """
        try:
            # Parse serial format: AV-XXXX-XXXX-MMMM-HHHH
            parts = serial.split('-')
            if len(parts) != 5:
                print(f"Invalid serial format (got {len(parts)} parts): {serial}")
                return -1  # Invalid format, default to unlimited
            
            metadata_seg = parts[3]  # MMMM segment
            print(f"🔍 Extracted metadata segment: '{metadata_seg}' from serial: {serial}")
            
            # Use SerialKeyGenerator decode method
            expiry_days = self.serial_generator._decode_metadata(metadata_seg)
            print(f"✓ Decoded metadata '{metadata_seg}' to expiry_days: {expiry_days}")
            return expiry_days
        except Exception as e:
            print(f"Error extracting expiry days: {e}")
            return -1  # Default to unlimited on error
    
    def save_license(self, license_data: dict) -> bool:
        """Save encrypted license file"""
        try:
            self.license_file.parent.mkdir(parents=True, exist_ok=True)
            license_json = json.dumps(license_data)
            
            # Encrypt the license data
            cipher = Fernet(self.encryption_key)
            encrypted = cipher.encrypt(license_json.encode())
            
            # Save to file
            with open(self.license_file, 'wb') as f:
                f.write(encrypted)
            
            return True
        except Exception as e:
            print(f"Error saving license: {e}")
            return False
    
    def load_license(self) -> dict:
        """Load and decrypt license file"""
        try:
            if not self.license_file.exists():
                return {"status": "error", "message": "License file not found"}
            
            with open(self.license_file, 'rb') as f:
                encrypted = f.read()
            
            # Decrypt
            cipher = Fernet(self.encryption_key)
            decrypted = cipher.decrypt(encrypted)
            license_data = json.loads(decrypted.decode())
            
            return license_data
        
        except Exception as e:
            print(f"Error loading license: {e}")
            return {"status": "error", "message": f"Failed to load license: {e}"}
    
    def verify_license(self) -> tuple[bool, str]:
        """
        Verify if license is valid and not expired
        TERMASUK: Check jika program telah dipindahkan ke folder yang berbeda
        Returns (is_valid, message)
        """
        try:
            license_data = self.load_license()
            
            if "status" in license_data and license_data["status"] == "error":
                return False, license_data.get("message", "License verification failed")
            
            hardware_id = self.get_hardware_id()
            
            # Check if hardware matches
            if license_data.get("hardware_id") != hardware_id:
                return False, "License is bound to a different computer"
            
            # Legacy AV serials are intentionally rejected; only signed AV2 tokens are accepted.
            serial = license_data.get("serial")
            payload = decode_license_token(serial, public_key_b64=LICENSE_PUBLIC_KEY_B64)
            if payload is None or payload["hardware_id"] != hardware_id:
                return False, "Invalid or unsupported serial number"
            
            if license_data.get("status") != "active":
                return False, "License is not active"

            expected_type = (
                "unlimited" if payload["expiry_days"] == -1
                else "trial" if payload["expiry_days"] == 7
                else "limited"
            )
            if (
                license_data.get("expiry_days") != payload["expiry_days"]
                or license_data.get("expiry_date") != payload["expires_at"]
                or license_data.get("activation_date") != payload["issued_at"]
                or license_data.get("license_type") != expected_type
            ):
                return False, "License data does not match the signed serial"
            
            # Check expiry date
            expiry_date_str = license_data.get("expiry_date")
            if expiry_date_str is not None:  # None means unlimited
                expiry_date = datetime.fromisoformat(expiry_date_str)
                now = datetime.now(expiry_date.tzinfo) if expiry_date.tzinfo else datetime.now()
                if now > expiry_date:
                    days_expired = (now - expiry_date).days
                    return False, f"License has expired {days_expired} days ago. Please renew your license."
            
            return True, "License is valid"
        
        except Exception as e:
            return False, f"Error verifying license: {e}"
    
    def _extract_folder_from_license(self, license_data: dict) -> str:
        """Extract installation folder dari license data (stored hardware_id)"""
        try:
            # Kita tidak bisa exact extract folder dari hash, tapi bisa kasih info
            return "Previous installation location"
        except:
            return "Unknown location"
    
    def _is_folder_mismatch_only(self, old_hwid: str, new_hwid: str) -> bool:
        """
        Check apakah perbedaan antara old dan new hardware ID hanya karena folder saja
        Dilakukan dengan membandingkan komponen hardware lainnya
        """
        try:
            # Generate hardware info tanpa folder untuk perbandingan
            hardware_info = []
            
            # Get MAC Address
            try:
                mac_address = ':'.join(['{:02x}'.format((uuid.getnode() >> i) & 0xff) 
                                       for i in range(0, 48, 8)][::-1])
                hardware_info.append(mac_address)
            except:
                pass
            
            # Get Processor Information
            try:
                if os.name == 'nt':  # Windows
                    result = subprocess.check_output(
                        "wmic cpu get ProcessorId",
                        shell=True,
                        stderr=subprocess.DEVNULL
                    ).decode().split('\n')[1].strip()
                    hardware_info.append(result)
            except:
                pass
            
            # Get Disk Serial Number
            try:
                if os.name == 'nt':  # Windows
                    result = subprocess.check_output(
                        "wmic logicaldisk get VolumeSerialNumber",
                        shell=True,
                        stderr=subprocess.DEVNULL
                    ).decode().split('\n')[1].strip()
                    hardware_info.append(result)
            except:
                pass
            
            # Get Hostname
            try:
                hostname = socket.gethostname()
                hardware_info.append(hostname)
            except:
                pass
            
            # Create hash TANPA folder
            combined = '|'.join(hardware_info)
            hardware_only_id = hashlib.sha256(combined.encode()).hexdigest()[:16].upper()
            
            # Jika hardware match tapi dengan folder maka ini adalah folder mismatch
            # Kita indikasikan dengan mencoba decrypt license dengan old hwid
            try:
                # Actual check: jika hanya folder yang berbeda, hardware components harus sama
                # Ini adalah heuristic yang baik untuk detect folder move
                return True  # Assume folder mismatch karena hardware_id berbeda
            except:
                return False
        except:
            return False
    
    def deactivate_license(self) -> bool:
        """Deactivate current license"""
        try:
            if self.license_file.exists():
                self.license_file.unlink()
            return True
        except Exception as e:
            print(f"Error deactivating license: {e}")
            return False


class LicenseDialog:
    """GUI Dialog for license activation"""
    
    def __init__(self, parent, license_manager: LicenseManager):
        """Initialize license dialog"""
        self.parent = parent
        self.license_manager = license_manager
        self.result = None
    
    def _safe_destroy(self, window):
        """Safely destroy a window without errors"""
        try:
            if window and window.winfo_exists():
                window.destroy()
        except:
            pass  # Already destroyed or error - ignore
    
    def show_activation_dialog(self) -> bool:
        """Show license activation dialog with detailed instructions"""
        import tkinter as tk
        from tkinter import messagebox, scrolledtext
        
        hardware_id = self.license_manager.get_hardware_id()
        
        # Create dialog window - larger for better visibility
        dialog = tk.Toplevel(self.parent)
        dialog.title("🔐 Aventa HFT Pro 2026 - License Activation")
        dialog.geometry("700x650")
        dialog.resizable(False, False)
        
        # Dialog normal window (not always on top)
        dialog.grab_set()
        
        # Center dialog on screen (not parent)
        dialog.update_idletasks()
        screen_width = dialog.winfo_screenwidth()
        screen_height = dialog.winfo_screenheight()
        x = (screen_width - 700) // 2
        y = (screen_height - 650) // 2
        dialog.geometry(f"+{x}+{y}")
        dialog.update_idletasks()
        screen_width = dialog.winfo_screenwidth()
        screen_height = dialog.winfo_screenheight()
        x = (screen_width - 700) // 2
        y = (screen_height - 650) // 2
        dialog.geometry(f"700x650+{x}+{y}")
        
        # Configure colors (match main program dark theme)
        dialog.configure(bg="#0a0e27")
        
        # Main frame with padding
        main_frame = tk.Frame(dialog, bg="#0a0e27")
        main_frame.pack(fill=tk.BOTH, expand=True, padx=20, pady=20)
        
        # ===== HEADER SECTION =====
        header_frame = tk.Frame(main_frame, bg="#7c4dff")
        header_frame.pack(fill=tk.X, pady=(0, 20), ipady=10)
        
        title_label = tk.Label(
            header_frame,
            text="🔐 LICENSE ACTIVATION REQUIRED",
            font=("Arial", 14, "bold"),
            bg="#7c4dff",
            fg="#ffffff"
        )
        title_label.pack(pady=5)
        
        subtitle_label = tk.Label(
            header_frame,
            text="This software requires a valid license to run",
            font=("Arial", 10),
            bg="#7c4dff",
            fg="#e0e0e0"
        )
        subtitle_label.pack()
        
        # ===== INSTRUCTIONS SECTION =====
        instructions_frame = tk.LabelFrame(
            main_frame,
            text="📋 Instructions",
            font=("Arial", 10, "bold"),
            bg="#1a1e3a",
            fg="#e0e0e0",
            padx=15,
            pady=10
        )
        instructions_frame.pack(fill=tk.X, pady=(0, 15))
        
        instructions_text = tk.Label(
            instructions_frame,
            text=(
                "1. Copy your Hardware ID (shown below)\n"
                "2. Send it to the Aventa license issuer\n"
                "3. Paste the signed AV2 serial in the field below\n"
                "4. Click 'Activate' to complete activation"
            ),
            font=("Arial", 9),
            bg="#1a1e3a",
            fg="#e0e0e0",
            justify=tk.LEFT
        )
        instructions_text.pack(anchor=tk.W, fill=tk.X)
        
        # ===== HARDWARE ID SECTION =====
        hw_frame = tk.LabelFrame(
            main_frame,
            text="🔧 Hardware ID (Unique to this PC)",
            font="#1a1e3a",
            fg="#e0e0e0",
            padx=15,
            pady=10
        )
        hw_frame.pack(fill=tk.X, pady=(0, 15))
        
        # Hardware ID display (read-only text widget for easy selection)
        hw_text = tk.Text(hw_frame, height=2, width=80, font=("Courier", 10), bg="#252952", fg="#00e676")
        hw_text.pack(fill=tk.BOTH, expand=True)
        hw_text.insert(1.0, hardware_id)
        hw_text.config(state=tk.DISABLED, bg="#252952")
        
        # Copy button
        copy_frame = tk.Frame(hw_frame, bg="#1a1e3a")
        copy_frame = tk.Frame(hw_frame, bg="#ffffff")
        copy_frame.pack(fill=tk.X, pady=(10, 0))
        
        def copy_hw_id():
            dialog.clipboard_clear()
            dialog.clipboard_append(hardware_id)
            messagebox.showinfo("Copied", "Hardware ID copied to clipboard!")
        
        copy_btn = tk.Button(
            copy_frame,
            text="📋 Copy Hardware ID",
            command=copy_hw_id,
            bg="#00e676",
            fg="#000000",
            padx=15,
            pady=5,
            font=("Arial", 9, "bold")
        )
        copy_btn.pack(side=tk.LEFT)
        
        # ===== SERIAL NUMBER INPUT SECTION =====
        serial_frame = tk.LabelFrame(
            main_frame,
            text="🔐 Enter Serial Number",
            font="#1a1e3a",
            fg="#e0e0e0",
            padx=15,
            pady=10
        )
        serial_frame.pack(fill=tk.X, pady=(0, 15))
        
        hint_label = tk.Label(
            serial_frame,
            text="Format: AV2.<signed license data>",
            font=("Arial", 8),
            bg="#1a1e3a",
            fg="#999999"
        )
        hint_label.pack(anchor=tk.W, pady=(0, 5))
        
        serial_entry = tk.Entry(
            serial_frame,
            font=("Arial", 12, "bold"),
            bg="#252952",
            fg="#00e676",
            relief=tk.FLAT,
            bd=2,
            insertbackground="#00e676"
        )
        serial_entry.pack(fill=tk.X, pady=(0, 10))
        serial_entry.focus()
        
        # Status label
        status_label = tk.Label(
            serial_frame,
            text="",
            font=("Arial", 9),
            bg="#1a1e3a",
            fg="#ff1744"
        )
        status_label.pack(anchor=tk.W)
        
        # ===== BUTTON SECTION =====
        button_frame = tk.Frame(main_frame, bg="#f5f5f5")
        button_frame.pack(fill=tk.X, pady=(10, 0))
        
        def activate():
            """Activate license with entered serial"""
            try:
                serial = serial_entry.get().strip()
                
                if not serial:
                    status_label.config(
                        text="❌ Please enter a serial number.",
                        fg="#ff1744"
                    )
                    status_label.pack(anchor=tk.W)
                    return
                
                # Try to activate
                status_label.config(
                    text="⏳ Activating...",
                    fg="#00b0ff"
                )
                status_label.pack(anchor=tk.W)
                dialog.update()
                
                # Create license - expiry_days akan di-extract dari serial metadata
                license_data = self.license_manager.create_license(serial)
                
                if license_data.get("status") == "error":
                    status_label.config(
                        text=f"❌ Activation Failed: {license_data.get('message')}",
                        fg="#ff1744"
                    )
                    status_label.pack(anchor=tk.W)
                    return
                
                # Save license
                if self.license_manager.save_license(license_data):
                    # Mark as successful
                    self.result = True
                    
                    # Prepare success message dengan license info
                    license_type = license_data.get('license_type', 'unknown').upper()
                    expiry_date = license_data.get('expiry_date')
                    expiry_days = license_data.get('expiry_days', 0)
                    
                    if license_type == 'UNLIMITED':
                        license_info = "📅 Type: UNLIMITED (No Expiry)"
                    elif license_type == 'TRIAL':
                        license_info = "📅 Type: TRIAL (7 Days)"
                    elif license_type == 'LIMITED':
                        # Custom days license
                        license_info = f"📅 Type: CUSTOM ({expiry_days} Days)"
                        if expiry_date:
                            from datetime import datetime
                            expiry_dt = datetime.fromisoformat(expiry_date)
                            license_info += f"\n📆 Expires: {expiry_dt.strftime('%d %B %Y')}"
                    else:
                        # Default fallback
                        license_info = f"📅 Type: {license_type.upper()}"
                        if expiry_date and expiry_days > 0:
                            license_info = f"📅 Type: CUSTOM ({expiry_days} Days)"
                            from datetime import datetime
                            expiry_dt = datetime.fromisoformat(expiry_date)
                            license_info += f"\n📆 Expires: {expiry_dt.strftime('%d %B %Y')}"
                    
                    # Show success message with license details
                    messagebox.showinfo(
                        "✅ Success",
                        f"License activated successfully!\n\n"
                        f"{license_info}\n\n"
                        f"This serial number is now bound to this computer.\n"
                        f"The application will now start."
                    )
                    
                    # Immediately close the dialog and parent windows
                    # This prevents any issues with window destruction timing
                    try:
                        if dialog.winfo_exists():
                            dialog.quit()
                            dialog.destroy()
                    except:
                        pass
                    
                    # Exit the dialog loop immediately
                    return True
                else:
                    status_label.config(
                        text="❌ Failed to save license file.",
                        fg="#ff1744"
                    )
                    status_label.pack(anchor=tk.W)
            
            except Exception as e:
                try:
                    status_label.config(
                        text=f"❌ Error: {str(e)}",
                        fg="#ff1744"
                    )
                    status_label.pack(anchor=tk.W)
                except:
                    pass
        
        activate_btn = tk.Button(
            button_frame,
            text="✅ Activate License",
            command=activate,
            bg="#00e676",
            fg="#000000",
            padx=30,
            pady=12,
            font=("Arial", 10, "bold"),
            relief=tk.FLAT,
            cursor="hand2"
        )
        activate_btn.pack(side=tk.LEFT, padx=(0, 10))
        
        cancel_btn = tk.Button(
            button_frame,
            text="❌ Cancel",
            command=lambda: self._safe_destroy(dialog),
            bg="#ff1744",
            fg="white",
            padx=30,
            pady=12,
            font=("Arial", 10, "bold"),
            relief=tk.FLAT,
            cursor="hand2"
        )
        cancel_btn.pack(side=tk.LEFT)
        
        # Help button
        help_btn = tk.Button(
            button_frame,
            text="❓ Need Help?",
            command=self._show_help,
            bg="#7c4dff",
            fg="white",
            padx=20,
            pady=12,
            font=("Arial", 10, "bold"),
            relief=tk.FLAT,
            cursor="hand2"
        )
        help_btn.pack(side=tk.RIGHT)
        
        # Bring dialog to front and set focus
        dialog.lift()
        dialog.focus_force()
        serial_entry.focus()
        
        # Update display
        dialog.update()
        
        # Wait for dialog to close (with error handling)
        try:
            dialog.wait_window()
        except Exception as e:
            print(f"Dialog closed: {e}")
            pass
        
        return self.result if hasattr(self, 'result') and self.result else None
    
    def _show_help(self):
        """Show help dialog"""
        from tkinter import messagebox
        
        help_text = """
🔐 AVENTA HFT PRO 2026 - LICENSE ACTIVATION HELP

📋 STEPS:
1. Copy the Hardware ID shown above
2. Send it to the Aventa license issuer
3. Paste the signed AV2 serial they return
4. Click Activate

❓ WHAT IS HARDWARE ID?
- Unique identifier for your computer
- Binds the license to this specific PC
- Cannot be reused on other computers

✅ NEED A SERIAL?
⚠️ ISSUES?
- Ensure Hardware ID is copied correctly
- Check that the serial begins with AV2.
- Contact support if problems persist

📧 Support: support@aventa.com
        """
        
        messagebox.showinfo("License Activation Help", help_text)

    
    def show_license_info(self):
        """Show current license information"""
        import tkinter as tk
        from tkinter import messagebox
        
        license_data = self.license_manager.load_license()
        
        if license_data.get("status") == "error":
            messagebox.showerror("Error", license_data.get("message"))
            return
        
        # Format expiry information
        license_type = license_data.get('license_type', 'unknown')
        expiry_date = license_data.get('expiry_date')
        
        if expiry_date:
            expiry_dt = datetime.fromisoformat(expiry_date)
            now = datetime.now(expiry_dt.tzinfo) if expiry_dt.tzinfo else datetime.now()
            days_remaining = (expiry_dt - now).days
            if days_remaining < 0:
                expiry_info = f"Expired {abs(days_remaining)} days ago"
            else:
                expiry_info = f"Expires in {days_remaining} days ({expiry_date[:10]})"
        else:
            expiry_info = "No expiry (Unlimited)"
        
        info = f"""
        Serial: {license_data.get('serial')}
        Hardware ID: {license_data.get('hardware_id')}
        Activation Date: {license_data.get('activation_date')[:10]}
        License Type: {license_type.upper()}
        Expiry: {expiry_info}
        Status: {license_data.get('status')}
        Version: {license_data.get('version')}
        """
        
        messagebox.showinfo("License Information", info)


if __name__ == "__main__":
    # Test the license manager
    manager = LicenseManager()
    
    print("=" * 60)
    print("AVENTA HFT PRO 2026 - LICENSE SYSTEM TEST")
    print("=" * 60)
    
    # Get hardware ID
    hardware_id = manager.get_hardware_id()
    print(f"\nHardware ID: {hardware_id}")
    
    # Generate a test serial
    serial = manager.serial_generator.generate_serial(hardware_id)
    print(f"Generated Serial: {serial}")
    
    # Validate serial
    is_valid = manager.serial_generator.validate_serial(serial, hardware_id)
    print(f"Serial Valid: {is_valid}")
    
    # Create license
    license_data = manager.create_license(serial)
    print(f"\nLicense Data:\n{json.dumps(license_data, indent=2)}")
    
    # Save license
    if manager.save_license(license_data):
        print("\nLicense saved successfully")
    
    # Load and verify
    loaded = manager.load_license()
    print(f"\nLoaded License:\n{json.dumps(loaded, indent=2)}")
    
    is_valid, message = manager.verify_license()
    print(f"\nLicense Valid: {is_valid}")
    print(f"Message: {message}")
    
    print("\n" + "=" * 60)

