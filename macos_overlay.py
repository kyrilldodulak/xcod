"""«Поверх» на macOS: вікно на всіх робочих столах і над чужими програмами на весь екран.

Ідея з версії Антона. Над чужим повноекранним вікном macOS показує лише вікна accessory-застосунку
(без іконки в Dock), самих прапорців collectionBehavior замало. Тому, поки «поверх» увімкнено,
Xcod стає accessory, а коли вимкнено, знову звичайний застосунок, який можна розгорнути на весь
екран чи поставити в Split View.
"""

import logging
import sys
from ctypes import c_void_p

logger = logging.getLogger(__name__)


def available() -> bool:
    try:
        import AppKit  # noqa: F401
        import objc  # noqa: F401
        return True
    except ImportError:
        return False


def ns_window(widget):
    """NSWindow віджета. None, якщо це не macOS, немає pyobjc або вікно ще не створене."""
    if sys.platform != "darwin":
        return None
    try:
        import objc

        native_id = int(widget.winId())
        if not native_id:
            return None
        return objc.objc_object(c_void_p=c_void_p(native_id)).window()
    except Exception:
        logger.exception("NSWindow")
        return None


def set_capture_hidden(widget, hidden: bool) -> bool:
    """Прибирає вікно з демонстрації екрана, запису й знімків; на своєму екрані воно лишається."""
    window = ns_window(widget)
    if window is None:
        return False
    try:
        import AppKit as AK
        window.setSharingType_(AK.NSWindowSharingNone if hidden else AK.NSWindowSharingReadOnly)
        return True
    except Exception:
        logger.exception("sharingType")
        return False


def apply(widget, on: bool, policy: bool = True) -> bool:
    """Вмикає/знімає режим «поверх» на вже створеному NSWindow. False, якщо це не macOS або без pyobjc."""
    if sys.platform != "darwin":
        return False
    try:
        import AppKit as AK

        window = ns_window(widget)
        if window is None:
            return False

        if policy:
            app = AK.NSApplication.sharedApplication()
            want = AK.NSApplicationActivationPolicyAccessory if on else AK.NSApplicationActivationPolicyRegular
            if app.activationPolicy() != want:
                app.setActivationPolicy_(want)

        overlay = (AK.NSWindowCollectionBehaviorCanJoinAllSpaces
                   | AK.NSWindowCollectionBehaviorFullScreenAuxiliary
                   | AK.NSWindowCollectionBehaviorCanJoinAllApplications
                   | AK.NSWindowCollectionBehaviorStationary)
        normal = AK.NSWindowCollectionBehaviorFullScreenPrimary  # своє вікно на весь екран і Split View
        conflicting = (AK.NSWindowCollectionBehaviorMoveToActiveSpace
                       | AK.NSWindowCollectionBehaviorFullScreenPrimary
                       | AK.NSWindowCollectionBehaviorFullScreenNone
                       | AK.NSWindowCollectionBehaviorManaged
                       | AK.NSWindowCollectionBehaviorTransient
                       | AK.NSWindowCollectionBehaviorPrimary
                       | AK.NSWindowCollectionBehaviorAuxiliary)
        b = int(window.collectionBehavior())
        if on:
            window.setCollectionBehavior_((b & ~conflicting) | overlay)
            # max: модальний діалог уже стоїть вище за floating, не опускати його
            window.setLevel_(max(int(window.level()), AK.NSFloatingWindowLevel))
        else:
            window.setCollectionBehavior_((b & ~overlay) | normal)
            window.setLevel_(AK.NSNormalWindowLevel)
        window.setHidesOnDeactivate_(False)
        return True
    except Exception:
        logger.exception("macOS overlay")
        return False
