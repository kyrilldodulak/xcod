// Запускач Xcod.app: стартує python з venv проєкту як дочірній процес і чекає на нього.
// Лишаємося батьком (не exec), щоб macOS вважала "відповідальним" процесом саме Xcod.app:
// тоді запит дозволу на мікрофон іде від імені Xcod, а не Python чи Термінала.
import Foundation

let root = "__PROJECT_ROOT__"
let python = root + "/.venv/bin/python"
let script = root + "/main.py"
let logDir = root + "/logs"

try? FileManager.default.createDirectory(atPath: logDir, withIntermediateDirectories: true)
FileManager.default.changeCurrentDirectoryPath(root)

var actions: posix_spawn_file_actions_t? = nil
posix_spawn_file_actions_init(&actions)
let logPath = logDir + "/app.log"
posix_spawn_file_actions_addopen(&actions, 1, logPath, O_WRONLY | O_CREAT | O_APPEND, 0o644)
posix_spawn_file_actions_adddup2(&actions, 1, 2)

var env = ProcessInfo.processInfo.environment
env["XCOD_BUNDLE"] = Bundle.main.bundlePath
let envp: [UnsafeMutablePointer<CChar>?] = env.map { strdup("\($0.key)=\($0.value)") } + [nil]
let argv: [UnsafeMutablePointer<CChar>?] = [strdup(python), strdup(script), nil]

var pid: pid_t = 0
let rc = posix_spawn(&pid, python, &actions, nil, argv, envp)
if rc != 0 {
    let msg = "Xcod: не вдалося запустити \(python): \(String(cString: strerror(rc)))\n"
    FileHandle.standardError.write(msg.data(using: .utf8)!)
    exit(1)
}
var status: Int32 = 0
waitpid(pid, &status, 0)
exit(0)
