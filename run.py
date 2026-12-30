"""程式進入點。

  run.py                       → 開啟 GUI
  run.py --engine yt-dlp ...   → 以內建 yt-dlp Python 模組執行（備援引擎）
  run.py --engine youtube-dl … → 以內建 Python 執行 youtube-dl zipapp（備援引擎）
"""
import sys

if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--engine":
        from ytbatch.engine import engine_main
        engine_main(sys.argv[2:])
    else:
        from ytbatch.gui import main
        main()
