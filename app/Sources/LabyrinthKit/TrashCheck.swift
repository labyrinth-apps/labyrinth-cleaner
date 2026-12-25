import Foundation
import Darwin

public enum TrashTarget: Equatable { case downloadsFile, archive, application, modelFile, lmStudioModel }
public struct TrashRefusal: Error, Equatable { public let message: String }

/// `realpath(3)` as a String; nil if the path does not resolve.
public func realpathString(_ path: String) -> String? {
    guard let r = realpath(path, nil) else { return nil }
    defer { free(r) }
    return String(cString: r)
}

private let slash = UInt8(ascii: "/")

private func cstr(_ bytes: [UInt8]) -> [CChar] { bytes.map { CChar(bitPattern: $0) } + [0] }

/// File type, owner and size from one lstat (never follows a symlink).
private func lstatInfo(_ bytes: [UInt8]) -> (mode: mode_t, uid: uid_t, size: off_t)? {
    var st = stat()
    guard lstat(cstr(bytes), &st) == 0 else { return nil }
    return (st.st_mode & S_IFMT, st.st_uid, st.st_size)
}

private func lstatMode(_ bytes: [UInt8]) -> mode_t? { lstatInfo(bytes)?.mode }

/// `parts` starts with all of `prefix` and has at least one more component.
private func isBelow(_ parts: [[UInt8]], _ prefix: [[UInt8]]) -> Bool {
    parts.count > prefix.count && Array(parts.prefix(prefix.count)) == prefix
}

private func realpathBytes(_ bytes: [UInt8]) -> [UInt8]? {
    guard let r = realpath(cstr(bytes), nil) else { return nil }
    defer { free(r) }
    return Array(UnsafeBufferPointer(start: UnsafeRawPointer(r).assumingMemoryBound(to: UInt8.self),
                                     count: strlen(r)))
}

/// Components of an absolute path, split on raw bytes (never on grapheme clusters).
/// nil if not absolute, or any component is empty, "." or ".." or the path holds a NUL.
private func cleanComponents(_ bytes: [UInt8]) -> [[UInt8]]? {
    guard bytes.first == slash, !bytes.contains(0) else { return nil }
    let parts = bytes.dropFirst().split(separator: slash, omittingEmptySubsequences: false).map { Array($0) }
    let dot: [UInt8] = [0x2E], dotdot: [UInt8] = [0x2E, 0x2E]
    if parts.contains(where: { $0.isEmpty || $0 == dot || $0 == dotdot }) { return nil }
    return parts
}

private func b(_ s: String) -> [UInt8] { Array(s.utf8) }

/// ASCII letters lowercased, every other byte kept (APFS compares names case-insensitively).
private func asciiLower(_ bytes: [UInt8]) -> [UInt8] {
    bytes.map { (0x41...0x5A).contains($0) ? $0 + 0x20 : $0 }
}

/// devclean_models.MODEL_EXTS: the model file extensions, lowercase. Never `.bin`.
let modelFileExtensions = [".safetensors", ".gguf", ".ggml", ".ckpt", ".pt", ".pth", ".onnx", ".mlmodel"]
/// devclean_core.LARGE_MIN_SIZE: a model file must be strictly larger than this.
let modelFileMinSize: off_t = 500 * 1024 * 1024

/// First folders below home a model file never moves from, lowercase: ~/Library, ~/.cache and
/// the home folders of devclean_core.protected_paths (Downloads files keep their own rule, Xcode
/// Archives are in ~/Library). ~/Applications too, in any letter case: apps have their own rule.
private let modelFileDeniedTop = ["library", ".cache", ".trash", "downloads", "desktop", "pictures",
                                  "movies", "music", ".ssh", "applications"].map(b)
/// protected_paths' `~/.android/avd`, lowercase.
private let modelFileDeniedPrefix = [".android", "avd"].map(b)

private func hasModelExtension(_ name: [UInt8]) -> Bool {
    let lower = asciiLower(name)
    return modelFileExtensions.contains { lower.count >= $0.utf8.count && lower.suffix($0.utf8.count) == b($0)[...] }
}

/// devclean_modelapps.LMS_ROOTS: LM Studio's models folders below home, now and in older versions.
/// A model is the folder exactly two levels below: `<publisher>/<model>`.
private let lmStudioRoots = [[".lmstudio", "models"], [".cache", "lm-studio", "models"]].map { $0.map(b) }

/// Why a model file at `rel` (components below home) is never moved, or nil.
private func modelFileDenied(_ rel: [[UInt8]]) -> String? {
    let lower = rel.map(asciiLower)
    if modelFileDeniedTop.contains(lower[0]) || Array(lower.prefix(2)) == modelFileDeniedPrefix {
        return "model files are never moved from ~/\(String(decoding: rel[0], as: UTF8.self))"
    }
    return nil
}

/// Mirrors devclean_core's REVIEW rules. lstat (no-follow) on every component below `home`
/// (below `/` for the system Applications folder, which only the real home may use).
/// Model files (devclean_models): a regular file below home, in a folder, with a model
/// extension (ASCII case-insensitive), larger than 500 MB, never in ~/Library, ~/.cache, the
/// Trash, Downloads or a protected folder. Checked only when no other rule's place matches.
/// LM Studio models (devclean_modelapps): a real folder exactly `<publisher>/<model>` below one of
/// its models folders, owned by the user. The whole folder moves.
/// Every comparison and every syscall uses the raw bytes of `path`.
public func checkTrashable(path: String, home: String, isRealHome: Bool,
                           uid: uid_t = getuid()) -> Result<TrashTarget, TrashRefusal> {
    func refuse(_ why: String) -> Result<TrashTarget, TrashRefusal> {
        .failure(TrashRefusal(message: why))
    }
    // Moving a root-owned app is Finder's job (with its own password prompt), never this one's.
    guard uid != 0 else { return refuse("never runs as root") }
    let pathBytes = b(path)
    guard let homeParts = cleanComponents(b(home)) else { return refuse("not a clean absolute home: \(home)") }
    guard let pathParts = cleanComponents(pathBytes) else { return refuse("not a clean absolute path: \(path)") }
    let systemApps = [b("Applications")]
    let inSystemApps = isRealHome && isBelow(pathParts, systemApps)
    let inHome = isBelow(pathParts, homeParts)
    guard inSystemApps || inHome else { return refuse("not inside the home folder: \(path)") }
    // Components that are lstat-ed, and the bytes of the folder they hang off.
    let baseParts = inSystemApps ? [] : homeParts
    let rel = Array(pathParts.dropFirst(baseParts.count))

    // Application roots, relative to `/`: every root is checked against the full path.
    var appRoots: [[[UInt8]]] = [homeParts + [b("Applications")]]
    appRoots.append(isRealHome ? systemApps : homeParts + [b(".fixture-root"), b("Applications")])

    let target: TrashTarget
    let wantMode: mode_t
    if let root = appRoots.first(where: { isBelow(pathParts, $0) }) {
        let depth = pathParts.count - root.count
        guard depth == 1 || depth == 2, pathParts.last!.count > 4, pathParts.last!.suffix(4) == b(".app")[...] else {
            return refuse("not an application bundle: \(path)")
        }
        // Mirrors the core: never a bundle inside another bundle (Foo.app/Bar.app).
        if depth == 2, pathParts[pathParts.count - 2].suffix(4) == b(".app")[...] {
            return refuse("inside another application: \(path)")
        }
        target = .application
        wantMode = S_IFDIR
    } else if rel[0] == b("Downloads") && (rel.count == 2 || rel.count == 3) {
        target = .downloadsFile
        wantMode = S_IFREG
    } else if rel.count == 6, Array(rel.prefix(4)) == ["Library", "Developer", "Xcode", "Archives"].map(b),
              rel[5].count > 0, rel[5].suffix(10) == b(".xcarchive")[...] {
        target = .archive
        wantMode = S_IFDIR
    } else if inHome, !inSystemApps, let root = lmStudioRoots.first(where: { isBelow(rel, $0) }),
              rel.count == root.count + 2 {
        // Before the model file rule: a model's folder may be named like a file.
        target = .lmStudioModel
        wantMode = S_IFDIR
    } else if inHome, !inSystemApps, rel.count >= 2, hasModelExtension(rel[rel.count - 1]) {
        if let why = modelFileDenied(rel) { return refuse("\(why): \(path)") }
        target = .modelFile
        wantMode = S_IFREG
    } else {
        return refuse("not a Downloads file, an Xcode archive, an application bundle or a model file: \(path)")
    }

    // Walk the path's own bytes: the string checked is the string acted on.
    var cur = Array(pathBytes.prefix(baseParts.reduce(0) { $0 + $1.count + 1 }))
    var owner: uid_t? = nil
    var size: off_t = 0
    for (i, comp) in rel.enumerated() {
        cur += [slash] + comp
        let shown = String(decoding: cur, as: UTF8.self)
        guard let info = lstatInfo(cur) else { return refuse("\(shown) is gone") }
        let mode = info.mode
        owner = info.uid
        size = info.size
        if mode == S_IFLNK { return refuse("is a symlink: \(shown)") }
        if i < rel.count - 1 {
            if mode != S_IFDIR { return refuse("not a folder: \(shown)") }
        } else if mode != wantMode {
            switch target {
            case .downloadsFile, .modelFile: return refuse("not a regular file: \(shown)")
            case .archive: return refuse("not an .xcarchive folder: \(shown)")
            case .application: return refuse("not an application bundle: \(shown)")
            case .lmStudioModel: return refuse("not a model folder: \(shown)")
            }
        }
    }
    if target == .application || target == .lmStudioModel, owner != uid { return refuse("not owned by you: \(path)") }
    if target == .modelFile, size <= modelFileMinSize {
        return refuse("a model file must be larger than 500 MB: \(path)")
    }
    // Mirrors the core's `realpath(path) != path` refusal.
    guard let real = realpathBytes(pathBytes), real == pathBytes else {
        return refuse("resolves elsewhere: \(path)")
    }
    return .success(target)
}

/// Exit codes: 0 moved, 2 usage, 3 refused (message starts "REFUSED: "), 4 move failed.
/// `arguments` excludes the program name: `--home H PATH`.
public func runTrashHelper(arguments: [String], realHome: String,
                           trash: (URL) throws -> Void) -> (code: Int32, message: String) {
    guard arguments.count == 3, arguments[0] == "--home", arguments[2].hasPrefix("/") else {
        return (2, "usage: labyrinth-trash --home HOME ABSOLUTE_PATH")
    }
    guard let home = realpathString(arguments[1]) else {
        return (2, "usage: --home does not resolve: \(arguments[1])")
    }
    let path = arguments[2]
    if case .failure(let refusal) = checkTrashable(path: path, home: home, isRealHome: home == realHome) {
        return (3, "REFUSED: \(refusal.message)")
    }
    if home == realHome {
        do {
            try trash(URL(fileURLWithPath: path))
            return (0, "")
        } catch {
            return (4, "move to Trash failed: \(error.localizedDescription)")
        }
    }
    return moveIntoFixtureTrash(path: path, home: home)
}

private func moveIntoFixtureTrash(path: String, home: String) -> (code: Int32, message: String) {
    let trashDir = home + "/.Trash"
    switch lstatMode(b(trashDir)) {
    case nil:
        if mkdir(trashDir, 0o700) != 0 && errno != EEXIST {
            return (4, "cannot create \(trashDir): \(String(cString: strerror(errno)))")
        }
        fallthrough
    case S_IFDIR?:
        // Re-check after creation: a racing symlink must not be followed.
        if lstatMode(b(trashDir)) != S_IFDIR { return (3, "REFUSED: \(trashDir) is not a plain folder") }
    default:
        return (3, "REFUSED: \(trashDir) is a symlink or not a folder")
    }
    let name = (path as NSString).lastPathComponent as NSString
    let ext = name.pathExtension
    let stem = name.deletingPathExtension
    var n = 1
    while true {
        let candidate = n == 1 ? String(name) : (ext.isEmpty ? "\(stem) \(n)" : "\(stem) \(n).\(ext)")
        let dest = trashDir + "/" + candidate
        // RENAME_EXCL: atomic never-overwrite.
        if renamex_np(path, dest, UInt32(RENAME_EXCL)) == 0 { return (0, "") }
        if errno == EEXIST { n += 1; continue }
        return (4, "move failed: \(String(cString: strerror(errno)))")
    }
}
