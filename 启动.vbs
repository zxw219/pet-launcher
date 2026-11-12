' 静默启动桌宠启动器（无控制台窗口）
Set shell = CreateObject("WScript.Shell")
shell.CurrentDirectory = "C:\Users\Administrator\Desktop\pet-launcher"
shell.Run """C:\Users\Administrator\AppData\Local\Programs\Python\Python312\pythonw.exe"" """ & _
          shell.CurrentDirectory & "\app.py""", 0, False
