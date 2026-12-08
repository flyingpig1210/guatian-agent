@echo off
chcp 936 >nul 2>&1
setlocal
if "%~1"=="--silent" set "SILENT=1"

rem ==========================================================
rem  one-key daily run
rem  fetch recent 7 days of weibo hot-search archive,
rem  register NEW items only. Never writes the panel.
rem  一键跑批：抓近 7 天存档，只把新增词条入库。
rem  只抓数据，不写面板、不改任何瓜。
rem ==========================================================

rem [1] python absolute path (python is NOT in system PATH here)
set "PY=D:\software\python\python.exe"

rem [2] locate tool folder from this bat's own location
set "BASE=%~dp0"
set "WORK=%BASE%瓜田工具"
cd /d "%WORK%"
if errorlevel 1 goto CD_FAIL

rem [3] log folder
set "LOGDIR=%WORK%\日志"
if not exist "%LOGDIR%" mkdir "%LOGDIR%"

rem [4] timestamp via built-in powershell (locale independent)
set "STAMP="
for /f "delims=" %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd_HHmm"') do set "STAMP=%%i"
if not defined STAMP set "STAMP=error%RANDOM%"
set "LOG=%LOGDIR%\pipeline_%STAMP%.log"

echo ==========================================
echo   吃瓜复盘 · 一键跑批
echo   只抓数据，不写面板
echo ==========================================
echo 日志文件：%LOG%
echo 开始时间：%date% %time%
echo 正在抓近 7 天数据，通常 1~3 分钟，请稍等...
echo.

rem [5] run pipeline, all output appended to log
"%PY%" "run_pipeline.py" --days 7 1>>"%LOG%" 2>&1
set "RC=%errorlevel%"

rem [6] success / fail marker, ASCII only
echo.>>"%LOG%"
if "%RC%"=="0" (
  >>"%LOG%" echo SUCCESS
) else (
  >>"%LOG%" echo FAIL exit_code=%RC%
)

rem [7] newest result file: 新增对比 first, 运行摘要 as fallback
set "RESULT="
for /f "delims=" %%f in ('dir /b /o-n "输出\新增对比_*.txt" 2^>nul') do if not defined RESULT set "RESULT=%WORK%\输出\%%f"
if not defined RESULT for /f "delims=" %%f in ('dir /b /o-n "输出\运行摘要_*.txt" 2^>nul') do if not defined RESULT set "RESULT=%WORK%\输出\%%f"

rem [8] open the result file automatically
if defined RESULT (
  >>"%LOG%" echo RESULT_FILE_OK
if not defined SILENT start "" "%RESULT%"
  echo 已自动打开结果文件：%RESULT%
) else (
  >>"%LOG%" echo NO_RESULT_FILE
  echo 没找到结果文件，请把日志发给我。
)

rem [8.5] write fixed-name pointer "_最新结果.txt" for TRAE to read directly
set "PTR=%WORK%\输出\_最新结果.txt"
if not "%RC%"=="0" goto PTR_FAIL
if not defined RESULT goto SKIP_PTR
set "CLUSTER="
for /f "delims=" %%f in ('dir /b /o-n "输出\候选簇_*.md" 2^>nul') do if not defined CLUSTER set "CLUSTER=%WORK%\输出\%%f"
set "CMP=%RESULT%"
set "CLU=%CLUSTER%"
"%PY%" -c "import os,io,re,datetime;c=os.environ.get('CMP','');t=io.open(c,encoding='utf-8',errors='replace').read() if c and os.path.exists(c) else '';ln=[x for x in t.split('\n') if ' ~ ' in x];seg=ln[0] if ln else '';ds=re.findall('[0-9]{4}-[0-9]{2}-[0-9]{2}',seg);win=(ds[0]+' ~ '+ds[1]) if len(ds)>=2 else 'unknown';m=re.search('\u65b0\u589e ([0-9]+) \u6761\uff0c\u65e2\u6709 ([0-9]+) \u6761',t);nn=m.group(1) if m else '?';no=m.group(2) if m else '?';clu=os.environ.get('CLU','') or 'not found';p=os.environ['PTR'];now=datetime.datetime.now().isoformat(' ')[:16];io.open(p,'w',encoding='gbk',newline='\r\n').write('\u8dd1\u6279\u65f6\u523b: '+now+'\n''\u7a97\u53e3: '+win+'\n''\u65b0\u589e: '+nn+' \u6761 / \u65e2\u6709: '+no+' \u6761\n''\u65b0\u589e\u5bf9\u6bd4: '+c+'\n''\u5019\u9009\u7c07:   '+clu+'\n')"
echo 最新结果指针：%PTR%
goto SKIP_PTR

:PTR_FAIL
rem failure: keep last successful pointer, prepend a clear failure banner
set "FAILRC=%RC%"
"%PY%" -c "import os,io,datetime;p=os.environ['PTR'];rc=os.environ.get('FAILRC','?');now=datetime.datetime.now().isoformat(' ')[:16];old=io.open(p,encoding='gbk',errors='replace',newline='').read() if os.path.exists(p) else '';ls=[x for x in old.split('\r\n') if x.strip() and not x.startswith('\u3010')];head='\u3010\u5931\u8d25\u3011\u672c\u6b21\u8dd1\u6279\u5931\u8d25\uff08\u9000\u51fa\u7801 '+rc+'\uff0c'+now+'\uff09\uff0c'+('\u4ee5\u4e0b\u4e3a\u4e0a\u4e00\u6b21\u7ed3\u679c' if ls else '\u4e14\u6ca1\u6709\u627e\u5230\u4e0a\u4e00\u6b21\u7684\u6210\u529f\u7ed3\u679c');body='\r\n'.join(ls);io.open(p,'w',encoding='gbk',newline='').write(head+'\r\n'+(body+'\r\n' if body else ''))"
echo 最新结果指针（已标记失败）：%PTR%
:SKIP_PTR

rem [8.5] auto_draft: generate "draft to write into panel" (read-only, never edits melon-data.js)
if "%RC%"=="0" (
  "%PY%" "%WORK%\auto_draft.py" >>"%LOG%" 2>&1
  if errorlevel 1 echo [warn] auto_draft failed, run auto_draft.py manually later
)

rem [8.6] cleanup: remove batches/logs older than 7 days (keeps ledger, pointer, cache)
if "%RC%"=="0" (
  "%PY%" "%WORK%\cleanup_old.py" >>"%LOG%" 2>&1
  if errorlevel 1 echo [warn] cleanup_old failed, old files were kept
)

rem [9] add UTF-8 BOM to log so Notepad reads Chinese correctly
"%PY%" -c "import sys;p=sys.argv[1];b=open(p,'rb').read();open(p,'wb').write(b if b.startswith(b'\xef\xbb\xbf') else b'\xef\xbb\xbf'+b)" "%LOG%"

rem [10] closing hints
echo.
echo 跑完了，直接关掉这个窗口就行。
echo 提醒：双击只做"抓数据"，不会自动写进面板。

if not "%RC%"=="0" (
  echo.
  echo *** 出错了 *** 退出码 %RC%
  echo 请把日志发给我：%LOG%
  echo.
  if not defined SILENT pause
  exit /b %RC%
)

echo.
echo 日志位置：%LOG%
echo 窗口 15 秒后自动关闭。
if not defined SILENT ping -n 15 127.0.0.1 >nul
exit /b 0

:CD_FAIL
echo 打不开工作目录：%WORK%
if not defined SILENT pause
exit /b 1
