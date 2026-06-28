@echo off
chcp 65001 >nul
echo ============================================
echo  打包学习通抢座脚本为EXE
echo ============================================
echo.

REM 检查Python环境
python --version >nul 2>&1
if %errorlevel% neq 0 (
    echo [错误] 未找到Python，请先安装Python 3.8+
    pause
    exit /b 1
)

REM 安装依赖
echo [Step 1] 安装依赖...
pip install -r requirements.txt
pip install pyinstaller

REM 打包命令
echo.
echo [Step 2] 开始打包EXE...
echo （这可能需要1-3分钟，请耐心等待）
echo.

pyinstaller ^
    --onefile ^
    --console ^
    --name "图书馆抢座" ^
    --hidden-import=ddddocr ^
    --hidden-import=onnxruntime ^
    --hidden-import=PIL ^
    --hidden-import=requests ^
    --hidden-import=schedule ^
    --hidden-import=wxpusher ^
    --collect-all ddddocr ^
    --collect-all onnxruntime ^
    library_seat.py

echo.
if exist "dist\图书馆抢座.exe" (
    echo [成功] EXE已生成：dist\图书馆抢座.exe
    echo.
    echo 使用方法：
    echo   1. 先修改 library_seat.py 中的手机号、密码、segment_id
    echo   2. 重新打包：双击本bat文件
    echo   3. 运行 dist\图书馆抢座.exe
) else (
    echo [失败] 打包失败，请查看上方错误信息
)

echo.
pause
