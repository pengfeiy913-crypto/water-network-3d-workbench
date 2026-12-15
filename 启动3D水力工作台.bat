@echo off
setlocal
chcp 65001 >nul
title 供水管网 3D 水力工作台 v1.7

cd /d "%~dp0"
set PYTHONDONTWRITEBYTECODE=1

echo ====================================================================
echo   正在启动：供水管网 3D 水力工作台 v1.7
echo   工作目录：%cd%
echo   说明：启动后 1 秒将自动打开默认浏览器；关闭本窗口即可停止服务。
echo ====================================================================
echo.

set "PY_CMD="
py -3 --version >nul 2>&1
if not errorlevel 1 set "PY_CMD=py -3"
if not defined PY_CMD (
    python --version >nul 2>&1
    if not errorlevel 1 set "PY_CMD=python"
)

if not defined PY_CMD (
    echo [错误] 未检测到可用的 Python 3 环境（已自动排除 Windows 应用商店空壳）。
    echo        请先安装 Python 3.9 及以上版本（安装时勾选 Add Python to PATH）后重新运行。
    echo.
    pause
    exit /b 1
)

echo [环境] 已检测到 Python 启动命令：%PY_CMD%
%PY_CMD% -c "import numpy, PIL, matplotlib, xlsxwriter, ezdxf, shapely" >nul 2>&1
if errorlevel 1 (
    echo [错误] 检测到缺少必要 Python 依赖库（numpy / Pillow / matplotlib / xlsxwriter / ezdxf / shapely）。
    echo        请先在本目录打开命令行执行以下命令安装依赖：
    echo            pip install -r requirements.txt
    echo        （或执行：%PY_CMD% -m pip install -r requirements.txt）
    echo        安装完成后再次双击本脚本启动。
    echo.
    pause
    exit /b 1
)

%PY_CMD% -c "import win32com.client" >nul 2>&1
if errorlevel 1 (
    echo [提示] 未检测到 pywin32，工作台可正常启动，但回灌 Excel 时将跳过本机 Excel/WPS COM 重算门禁。
    echo        如需启用 COM 门禁，请执行：%PY_CMD% -m pip install pywin32
    echo.
)

%PY_CMD% "%~dp0server.py" --open-browser %*

if errorlevel 1 (
    echo.
    echo [提示] 工作台服务异常退出，请检查上方中文日志信息。
    pause
)
endlocal
