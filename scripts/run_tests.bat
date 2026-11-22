@echo off
rem ------------------------------------------------------------------------
rem  Radar Terrain Masking - run unit + QGIS/GRASS integration tests.
rem  Usage:  scripts\run_tests.bat [OSGEO4W_ROOT] [output_dir]
rem  Default OSGEO4W_ROOT: C:\OSGeo4W  (falls back to %LOCALAPPDATA%\Programs\OSGeo4W)
rem  Set QGIS_APP=qgis-ltr beforehand to test the LTR build.
rem ------------------------------------------------------------------------
setlocal
if not defined QGIS_APP set QGIS_APP=qgis
set "O4W=%~1"
if "%O4W%"=="" set "O4W=C:\OSGeo4W"
if not exist "%O4W%\bin\o4w_env.bat" set "O4W=%LOCALAPPDATA%\Programs\OSGeo4W"
if not exist "%O4W%\bin\o4w_env.bat" (
    echo OSGeo4W not found. Pass its folder as the first argument.
    exit /b 2
)
call "%O4W%\bin\o4w_env.bat"
rem same GRASS bootstrap as qgis.bat so the GRASS provider is available
for /d %%G in ("%OSGEO4W_ROOT%\apps\grass\grass*") do (
    if exist "%%G\etc\env.bat" (
        call "%%G\etc\env.bat"
        set "GRASSDIR=%%G"
    )
)
if defined GRASSDIR path %GRASSDIR%\lib;%GRASSDIR%\bin;%PATH%
path %OSGEO4W_ROOT%\apps\%QGIS_APP%\bin;%PATH%
set "QGIS_PREFIX_PATH=%OSGEO4W_ROOT:\=/%/apps/%QGIS_APP%"
set GDAL_FILENAME_IS_UTF8=YES
set "QT_PLUGIN_PATH=%OSGEO4W_ROOT%\apps\%QGIS_APP%\qtplugins;%OSGEO4W_ROOT%\apps\qt5\plugins"
set "PYTHONPATH=%OSGEO4W_ROOT%\apps\%QGIS_APP%\python;%PYTHONPATH%"
echo Testing against %QGIS_APP% in %OSGEO4W_ROOT%

cd /d "%~dp0.."
echo === Unit tests (numerical core) ===
python -m unittest discover -s tests -v || exit /b 1
echo.
echo === QGIS / GRASS integration tests ===
python tests\run_qgis_integration.py %2
exit /b %ERRORLEVEL%
