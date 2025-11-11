#!/usr/bin/env python3
"""
Copyright kaosko 2025. Licensed under GPL 3.0.

One-Finger Touchpad Scroll for libinput/evdev
See https://who-t.blogspot.com/2016/05/the-difference-between-uinput-and-evdev.html
Transforms single-finger touchpad movements into scroll events.
Press F9 to toggle scroll mode on/off.
"""

import evdev
from evdev import InputDevice, UInput, ecodes, AbsInfo
import sys
import signal
import threading

class TouchpadScroll:
    def __init__(self, device_path):
        self.device = InputDevice(device_path)
        self.scroll_mode = False
        self.last_x = None
        self.last_y = None
        self.tracking_slot = None
        self.finger_count = 0
        
        # Palm detection tracking
        self.palm_detected = False
        self.touch_pressure = {}  # Track pressure per slot
        self.touch_major = {}     # Track touch size per slot
        
        # Scroll accumulation for smooth slow scrolling
        self.scroll_accumulator_x = 0.0
        self.scroll_accumulator_y = 0.0
        
        # Get touchpad dimensions for edge detection
        self.get_touchpad_dimensions()
        
        # Sensitivity: adjust these to change scroll speed
        self.scroll_sensitivity_x = 13  # Higher = slower scrolling
        self.scroll_sensitivity_y = 13
        
        # Movement threshold - lowered to detect slow movements
        self.movement_threshold = 1  # Minimum pixel movement to register
        
        # Palm detection thresholds (may need tuning for your hardware)
        self.palm_pressure_threshold = 50  # Adjust based on your touchpad
        self.palm_size_threshold = 1200     # Adjust based on your touchpad
        
        # Create virtual keyboard for toggle detection (F9)
        self.setup_virtual_devices()
        
        print(f"Monitoring touchpad: {self.device.name}")
        print("Press F9 to toggle scroll mode")
        print(f"Scroll mode: {'ON' if self.scroll_mode else 'OFF'}")
        print(f"Touchpad dimensions: {self.max_x}x{self.max_y}")
        print(f"Palm detection enabled (pressure and edge-based)")
        
    def get_touchpad_dimensions(self):
        """Get touchpad dimensions for edge-based palm detection"""
        caps = self.device.capabilities()
        abs_caps = caps.get(ecodes.EV_ABS, [])
        
        self.max_x = None
        self.max_y = None
        self.edge_margin_percent = 0.1  # 10% edge margin for palm detection
        
        for cap in abs_caps:
            if isinstance(cap, tuple):
                code, absinfo = cap
                if code == ecodes.ABS_MT_POSITION_X or code == ecodes.ABS_X:
                    self.max_x = absinfo.max
                    self.min_x = absinfo.min
                elif code == ecodes.ABS_MT_POSITION_Y or code == ecodes.ABS_Y:
                    self.max_y = absinfo.max
                    self.min_y = absinfo.min
        
        # Calculate edge zones
        if self.max_x and self.max_y:
            x_range = self.max_x - self.min_x
            y_range = self.max_y - self.min_y
            self.edge_left = self.min_x + (x_range * self.edge_margin_percent)
            self.edge_right = self.max_x - (x_range * self.edge_margin_percent)
            self.edge_top = self.min_y + (y_range * self.edge_margin_percent)
            self.edge_bottom = self.max_y - (y_range * self.edge_margin_percent)
    
    def is_palm_by_location(self, x, y):
        """Detect palm based on edge location"""
        if not (self.max_x and self.max_y):
            return False
        
        # Palm detection on left, right, and top edges (like libinput)
        if x < self.edge_left or x > self.edge_right:
            return True
        if y < self.edge_top:
            return True
        
        return False
        
    def setup_virtual_devices(self):
        """Create virtual input devices for scroll and touchpad passthrough"""
        # Virtual device for scroll events
        scroll_caps = {
            ecodes.EV_REL: [
                ecodes.REL_WHEEL,      # Vertical scroll
                ecodes.REL_HWHEEL,     # Horizontal scroll
            ],
            ecodes.EV_KEY: [
                ecodes.BTN_LEFT,
                ecodes.BTN_RIGHT,
            ]
        }
        self.uinput_scroll = UInput(scroll_caps, name='virtual-touchpad-scroll')
        
        # Virtual touchpad for passthrough when in scroll mode
        # Clone the original touchpad capabilities
        try:
            self.uinput_touchpad = UInput.from_device(self.device, name='virtual-touchpad-passthrough')
        except Exception as e:
            print(f"Warning: Could not create passthrough device: {e}")
            print("Cursor will still move during scrolling")
            self.uinput_touchpad = None
        
    def toggle_scroll_mode(self):
        """Toggle scroll mode on/off"""
        self.scroll_mode = not self.scroll_mode
        
        if self.scroll_mode:
            # Grab the device to prevent libinput from seeing events
            try:
                self.device.grab()
                print(f"\n{'='*50}")
                print(f"Scroll mode: ON - Touchpad now scrolls!")
                print(f"Cursor movement suppressed by device grab")
                print(f"{'='*50}\n")
            except Exception as e:
                print(f"Warning: Could not grab device: {e}")
                print("Cursor may still move during scrolling")
        else:
            # Ungrab to restore normal operation
            try:
                self.device.ungrab()
                print(f"\n{'='*50}")
                print(f"Scroll mode: OFF - Normal touchpad mode")
                print(f"{'='*50}\n")
            except Exception as e:
                print(f"Warning: Could not ungrab device: {e}")
        
        # Reset tracking when toggling
        self.last_x = None
        self.last_y = None
        self.finger_count = 0
        self.palm_detected = False
        self.scroll_accumulator_x = 0.0
        self.scroll_accumulator_y = 0.0
        
    def listen_for_toggle(self):
        """Listen for F9 key press in a separate thread"""
        try:
            # Try to find keyboard device
            devices = [InputDevice(path) for path in evdev.list_devices()]
            keyboard = None
            
            for device in devices:
                caps = device.capabilities().get(ecodes.EV_KEY, [])
                # Look for a device that has F9 key
                if ecodes.KEY_F9 in caps:
                    keyboard = device
                    break
            
            if not keyboard:
                print("Warning: Could not find keyboard for F9 toggle. Run manually with toggle.")
                return
                
            print(f"Listening for F9 on: {keyboard.name}")
            
            for event in keyboard.read_loop():
                if event.type == ecodes.EV_KEY and event.code == ecodes.KEY_F9 and event.value == 1:
                    self.toggle_scroll_mode()
                    
        except Exception as e:
            print(f"Toggle listener error: {e}")
    
    def process_event(self, event):
        """Process touchpad events and convert to scroll when in scroll mode"""
        
        # Track finger count and palm detection
        if event.type == ecodes.EV_ABS:
            if event.code == ecodes.ABS_MT_SLOT:
                self.tracking_slot = event.value
                
            elif event.code == ecodes.ABS_MT_TRACKING_ID:
                if event.value == -1:
                    # Finger lifted
                    self.finger_count = max(0, self.finger_count - 1)
                    if self.tracking_slot is not None:
                        # Clear palm detection data for this slot
                        self.touch_pressure.pop(self.tracking_slot, None)
                        self.touch_major.pop(self.tracking_slot, None)
                    if self.finger_count == 0:
                        self.last_x = None
                        self.last_y = None
                        self.palm_detected = False
                else:
                    # Finger placed
                    self.finger_count += 1
            
            # Track pressure for palm detection
            elif event.code == ecodes.ABS_MT_PRESSURE:
                if self.tracking_slot is not None:
                    self.touch_pressure[self.tracking_slot] = event.value
                    # Check if pressure indicates palm
                    if event.value > self.palm_pressure_threshold:
                        self.palm_detected = True
                        
            # Track touch size for palm detection
            elif event.code == ecodes.ABS_MT_TOUCH_MAJOR:
                if self.tracking_slot is not None:
                    self.touch_major[self.tracking_slot] = event.value
                    # Check if size indicates palm
                    if event.value > self.palm_size_threshold:
                        self.palm_detected = True
            
            # Only scroll if in scroll mode, exactly one finger, and no palm detected
            if self.scroll_mode and self.finger_count == 1 and not self.palm_detected:
                current_x = None
                current_y = None
                
                if event.code == ecodes.ABS_MT_POSITION_X or event.code == ecodes.ABS_X:
                    current_x = event.value
                    # Check for edge-based palm detection
                    if self.last_y is not None and self.is_palm_by_location(current_x, self.last_y):
                        self.palm_detected = True
                        return event
                    
                    if self.last_x is not None:
                        delta = current_x - self.last_x
                        if abs(delta) > self.movement_threshold:
                            # Accumulate fractional scroll amounts
                            self.scroll_accumulator_x += delta / self.scroll_sensitivity_x
                            
                            # Only send scroll events when we have at least 1 unit
                            scroll_amount = int(self.scroll_accumulator_x)
                            if scroll_amount != 0:
                                self.uinput_scroll.write(ecodes.EV_REL, ecodes.REL_HWHEEL, -scroll_amount)
                                self.uinput_scroll.syn()
                                # Subtract the sent amount, keeping the remainder
                                self.scroll_accumulator_x -= scroll_amount
                    # disable horizontal scrolling for now
                    #self.last_x = current_x
                    
                elif event.code == ecodes.ABS_MT_POSITION_Y or event.code == ecodes.ABS_Y:
                    current_y = event.value
                    # Check for edge-based palm detection
                    if self.last_x is not None and self.is_palm_by_location(self.last_x, current_y):
                        self.palm_detected = True
                        return event
                    
                    if self.last_y is not None:
                        delta = current_y - self.last_y
                        if abs(delta) > self.movement_threshold:
                            # Accumulate fractional scroll amounts
                            self.scroll_accumulator_y += delta / self.scroll_sensitivity_y
                            
                            # Only send scroll events when we have at least 1 unit
                            scroll_amount = int(self.scroll_accumulator_y)
                            if scroll_amount != 0:
                                self.uinput_scroll.write(ecodes.EV_REL, ecodes.REL_WHEEL, -scroll_amount)
                                self.uinput_scroll.syn()
                                # Subtract the sent amount, keeping the remainder
                                self.scroll_accumulator_y -= scroll_amount
                    self.last_y = current_y
        
        # When in scroll mode and device is grabbed, pass non-scroll events
        # to virtual touchpad for clicks and multi-finger gestures
        if self.scroll_mode and self.uinput_touchpad and (self.finger_count != 1 or self.palm_detected):
            # Pass through events that aren't single-finger movement
            if not (event.type == ecodes.EV_ABS and event.code in [
                ecodes.ABS_X, ecodes.ABS_Y, 
                ecodes.ABS_MT_POSITION_X, ecodes.ABS_MT_POSITION_Y
            ] and self.finger_count == 1):
                try:
                    self.uinput_touchpad.write_event(event)
                    self.uinput_touchpad.syn()
                except:
                    pass
        
        return event
    
    def run(self):
        """Main loop"""
        # Start toggle listener in background
        toggle_thread = threading.Thread(target=self.listen_for_toggle, daemon=True)
        toggle_thread.start()
        
        try:
            # Grab the device to prevent default handling when in scroll mode
            for event in self.device.read_loop():
                processed = self.process_event(event)
                
                # Note: In a full implementation, you'd need to create another
                # virtual touchpad to pass through events. This simplified version
                # just monitors and injects scroll events.
                
        except KeyboardInterrupt:
            print("\nExiting...")
        finally:
            self.cleanup()
    
    def cleanup(self):
        """Clean up resources"""
        try:
            self.device.ungrab()
        except:
            pass
        try:
            self.uinput_scroll.close()
        except:
            pass
        try:
            if self.uinput_touchpad:
                self.uinput_touchpad.close()
        except:
            pass
        try:
            self.device.close()
        except:
            pass

def find_touchpad():
    """Find the touchpad device"""
    devices = [InputDevice(path) for path in evdev.list_devices()]
    
    for device in devices:
        # Look for touchpad characteristics
        caps = device.capabilities()
        if ecodes.EV_ABS in caps:
            abs_caps = caps[ecodes.EV_ABS]
            # Check if it has multitouch capabilities
            if any(code in [item[0] if isinstance(item, tuple) else item 
                           for item in abs_caps] 
                   for code in [ecodes.ABS_MT_POSITION_X, ecodes.ABS_MT_POSITION_Y]):
                name_lower = device.name.lower()
                if 'touchpad' in name_lower or 'trackpad' in name_lower or 'synaptics' in name_lower:
                    return device.path
    
    return None

def main():
    print("One-Finger Touchpad Scroll for Wayland/KDE")
    print("="*50)
    
    # Find touchpad
    touchpad_path = find_touchpad()
    
    if not touchpad_path:
        print("\nError: Could not find touchpad device.")
        print("\nAvailable devices:")
        for path in evdev.list_devices():
            device = InputDevice(path)
            print(f"  {path}: {device.name}")
        print("\nPlease specify the device path manually:")
        print("  sudo python3 touchpad_scroll.py /dev/input/eventX")
        sys.exit(1)
    
    if len(sys.argv) > 1:
        touchpad_path = sys.argv[1]
    
    print(f"Using touchpad: {touchpad_path}\n")
    
    try:
        scroller = TouchpadScroll(touchpad_path)
        scroller.run()
    except PermissionError:
        print("\nError: Permission denied. This script needs access to input devices.")
        print("Run with sudo:")
        print(f"  sudo python3 {sys.argv[0]} {touchpad_path}")
        sys.exit(1)
    except Exception as e:
        print(f"\nError: {e}")
        sys.exit(1)

if __name__ == "__main__":
    main()
