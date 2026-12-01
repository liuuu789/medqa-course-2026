@echo off
chcp 936 >nul
setlocal
cd /d "%~dp0"

:MENU
echo ============================================
echo   医药问答系统 启动菜单
echo ============================================
echo   1  启动方案A（知识图谱）   端口 8000   热启动
echo   2  启动方案B（向量 RAG）   端口 8001   热启动
echo   3  两个都启动（热启动）
echo   4  停止两个方案
echo   5  重建镜像后启动（改过代码才需要，较慢）
echo   0  仅打开网页
echo ============================================
set /p choice=请输入序号并回车: 

if "%choice%"=="1" goto START_A
if "%choice%"=="2" goto START_B
if "%choice%"=="3" goto START_ALL
if "%choice%"=="4" goto STOP_ALL
if "%choice%"=="5" goto REBUILD
if "%choice%"=="0" goto OPEN_WEB
echo 无效输入，按任意键退出。
pause >nul
exit /b 1

:START_A
call :RUN_A
goto DONE

:START_B
call :RUN_B
goto DONE

:START_ALL
call :RUN_A
call :RUN_B
goto DONE

:STOP_ALL
pushd "%~dp0medqa-kg"
docker compose -p medqa_a down
popd
pushd "%~dp0medqa-rag"
docker compose -p medqa_b down
popd
echo 已停止。
goto DONE

:OPEN_WEB
start "" http://127.0.0.1:8000
start "" http://127.0.0.1:8001
goto DONE

:REBUILD
echo.
echo [重建] 正在重建镜像并启动，请耐心等待...
pushd "%~dp0medqa-kg"
docker compose -p medqa_a up -d --build --wait
popd
pushd "%~dp0medqa-rag"
docker compose -p medqa_b up -d --build --wait
popd
start "" http://127.0.0.1:8000
start "" http://127.0.0.1:8001
goto DONE

:RUN_A
echo.
echo [方案A] 热启动中（不重建镜像）...
pushd "%~dp0medqa-kg"
docker compose -p medqa_a up -d --no-build
set "RC=%errorlevel%"
popd
if not "%RC%"=="0" goto FAIL_A
call :WAIT_UP 8000
if errorlevel 1 goto FAIL_A
echo [方案A] 已就绪: http://127.0.0.1:8000
start "" http://127.0.0.1:8000
exit /b 0
:FAIL_A
echo [方案A] 启动失败：请确认 Docker Desktop 已运行、.env 已配置、端口 8000/27017/7474/7687 未被占用。
exit /b 1

:RUN_B
echo.
echo [方案B] 热启动中（不重建镜像）...
pushd "%~dp0medqa-rag"
docker compose -p medqa_b up -d --no-build
set "RC=%errorlevel%"
popd
if not "%RC%"=="0" goto FAIL_B
call :WAIT_UP 8001
if errorlevel 1 goto FAIL_B
echo [方案B] 已就绪: http://127.0.0.1:8001
start "" http://127.0.0.1:8001
exit /b 0
:FAIL_B
echo [方案B] 启动失败：请确认 Docker Desktop 已运行、.env 已配置、端口 8001/27018/6333/6334/11434 未被占用。
exit /b 1

:WAIT_UP
powershell -NoProfile -ExecutionPolicy Bypass -Command "$u='http://127.0.0.1:%1/health'; for($i=0;$i -lt 90;$i++){ try { $r=Invoke-WebRequest $u -UseBasicParsing -TimeoutSec 3; if($r.StatusCode -eq 200){ exit 0 } } catch {} Start-Sleep 2 }; exit 1"
exit /b %errorlevel%

:DONE
echo.
pause
