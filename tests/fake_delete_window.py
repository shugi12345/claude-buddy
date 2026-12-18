"""Harmless test window with a button named 'Delete' (only writes a marker file when clicked)."""
import sys

from PySide6.QtWidgets import QApplication, QPushButton, QVBoxLayout, QWidget

marker = sys.argv[1]
app = QApplication(sys.argv)
w = QWidget()
w.setWindowTitle("Buddy Test Window")
lay = QVBoxLayout(w)
b = QPushButton("Delete")
b.clicked.connect(lambda: open(marker, "a").write("clicked\n"))
lay.addWidget(b)
w.resize(320, 140)
w.show()
app.exec()
