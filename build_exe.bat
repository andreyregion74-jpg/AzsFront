@echo off
rem Release build: exe, first-install package and signed update package (see tools\release.py)
python tools\release.py %*
