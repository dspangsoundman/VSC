# PyInstaller recipe for VSC.app. Build with tools/build_mac.sh on a Mac.
a = Analysis(["macapp_main.py"], datas=[("vsc/ui", "vsc/ui")], hiddenimports=["vsc.service"])
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="VSC", console=False)
coll = COLLECT(exe, a.binaries, a.datas, name="VSC")
app = BUNDLE(coll, name="VSC.app", icon="tools/VSC.icns", bundle_identifier="com.dspangsoundman.vsc", version="0.3.0", info_plist={
    "NSMicrophoneUsageDescription": "VSC records the audio channels coming from your console.",
    "NSLocalNetworkUsageDescription": "VSC talks to ProPresenter and your NAS on your network.",
    "NSRemovableVolumesUsageDescription": "VSC keeps finished recordings on the drive you chose.",
    "NSNetworkVolumesUsageDescription": "VSC keeps finished recordings on the share you chose.",
    "NSDocumentsFolderUsageDescription": "VSC keeps finished recordings in the folder you chose.",
    "NSDesktopFolderUsageDescription": "VSC keeps finished recordings in the folder you chose.",
    "NSDownloadsFolderUsageDescription": "VSC keeps finished recordings in the folder you chose.",
    "NSHighResolutionCapable": True,
    "LSMinimumSystemVersion": "12.0",
})
