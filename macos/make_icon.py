"""Малює іконку Xcod (1024x1024 PNG) засобами Qt: без сторонніх картинок."""
import sys
from PyQt6.QtCore import QRectF, Qt, QPointF
from PyQt6.QtGui import QColor, QGuiApplication, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QFont

app = QGuiApplication(sys.argv)
S = 1024
img = QImage(S, S, QImage.Format.Format_ARGB32)
img.fill(Qt.GlobalColor.transparent)
p = QPainter(img)
p.setRenderHint(QPainter.RenderHint.Antialiasing)
m = 100  # поля, як у стандартних іконок macOS
rect = QRectF(m, m, S - 2 * m, S - 2 * m)
g = QLinearGradient(rect.topLeft(), rect.bottomRight())
g.setColorAt(0, QColor("#2b2d42")); g.setColorAt(1, QColor("#11121c"))
path = QPainterPath(); path.addRoundedRect(rect, 185, 185)
p.fillPath(path, g)
# хвиля звуку
pen = QPen(QColor("#5ac8fa")); pen.setWidth(34); pen.setCapStyle(Qt.PenCapStyle.RoundCap)
p.setPen(pen)
heights = [90, 170, 260, 170, 300, 200, 110]
x0, step, cy = 290, 74, 430
for i, h in enumerate(heights):
    x = x0 + i * step
    p.drawLine(QPointF(x, cy - h / 2), QPointF(x, cy + h / 2))
# підпис
p.setPen(QColor("#ffffff"))
f = QFont("Helvetica Neue", 150); f.setBold(True)
p.setFont(f)
p.drawText(QRectF(m, 600, S - 2 * m, 220), Qt.AlignmentFlag.AlignCenter, "Xcod")
p.end()
img.save(sys.argv[1])
