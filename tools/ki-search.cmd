@echo off
setlocal
rem KI-Search standalone launcher. Uses KiCad's wxPython, not PCB Editor.
if defined KI_SEARCH_PYTHON (
    "%KI_SEARCH_PYTHON%" "%~dp0ki-search.py" %*
    if errorlevel 1 pause
    exit /b
)
if exist "%LocalAppData%\Programs\KiCad\10.0\bin\python.exe" (
    "%LocalAppData%\Programs\KiCad\10.0\bin\python.exe" "%~dp0ki-search.py" %*
    if errorlevel 1 pause
    exit /b
)
if exist "%ProgramFiles%\KiCad\10.0\bin\python.exe" (
    "%ProgramFiles%\KiCad\10.0\bin\python.exe" "%~dp0ki-search.py" %*
    if errorlevel 1 pause
    exit /b
)
py -3 "%~dp0ki-search.py" %*
if errorlevel 1 pause
