Xianyu Hunter Pro - Windows Release
===================================

This project is open source under the MIT License.
Source and releases: https://github.com/ruoxingzhi/Xianyu-Hunter-Pro

Package contents
----------------
XianyuHunterPro.exe    Main launcher. Without a READY account it opens account setup. With a READY account it starts the backend, admin console, and one monitor Profile.
Start-Backend.bat      Start the backend through the main launcher.
Account-Setup.bat      Open the account/Profile setup center.
使用教程.md            Chinese usage guide.
browser_extension\     Extension loaded into project-managed browser Profiles.
data\                  Runtime database directory.
profiles\              Project-managed browser Profile directory.
VERSION.txt            Desktop release version.

The Android APK is distributed as a separate asset on the GitHub Releases page. Some full packages may also include XianyuHunterPro-Android.apk.

First run
---------
1. Extract the complete ZIP. Do not run the EXE from inside the archive.
2. Double-click XianyuHunterPro.exe.
3. Create a Profile account and finish login until its status becomes READY.
4. Run XianyuHunterPro.exe again to start monitoring.
5. Use the short-lived pairing code in the admin console to connect the Android App.

Security
--------
Keep port 8000 on localhost or a trusted LAN. Never share data/auth.json, databases, browser Profiles, logs, cookies, or Android signing files.

This project is not affiliated with Xianyu, Alibaba Group, or their affiliates. Use it only in compliance with applicable law and platform terms.
