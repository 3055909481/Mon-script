from Mon.notification.manager import NotificationManager
from Mon.notification.tray import TraySystemNotifier
from Mon.util.os_support import IS_WINDOWS

__all__ = ['NotificationManager', 'TraySystemNotifier']

if IS_WINDOWS:
    from Mon.notification.system import WindowsSystemNotifier
    __all__.append('WindowsSystemNotifier')
