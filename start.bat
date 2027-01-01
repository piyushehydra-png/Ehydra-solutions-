@echo off
cd /d %~dp0
set /p APP_PASSWORD=Login password banayein: 
set /p GEMINI_API_KEY=Gemini API key (na ho to Enter): 
python app.py
pause
