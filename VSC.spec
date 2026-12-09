# PyInstaller recipe for VSC.app. Build with tools/build_mac.sh on a Mac.
a = Analysis(["macapp_main.py"], datas=[("vsc/ui", "vsc/ui")], hiddenimports=["vsc.service"])
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="VSC", console=False)
coll = COLLECT(exe, a.binaries, a.datas, name="VSC")
app = BUNDLE(coll, name="VSC.app", icon="tools/VSC.icns", bundle_identifier="com.dspangsoundman.vsc", version="0.2.0", info_plist={
    "NSMicrophoneUsageDescription": "VSC records the audio channels coming from your console.",
    "NSLocalNetworkUsageDescription": "VSC talks to ProPresenter and your NAS on your network.",
    "NSHighResolutionCapable": True,
    "LSMinimumSystemVersion": "12.0",
})
