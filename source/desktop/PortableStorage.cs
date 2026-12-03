using System;
using System.IO;

// Storage selection is independent of the UI and never falls back to AppData.
static class PortableStorage {
    public static string ReadSharedText(string file) {
        using(var stream=new FileStream(file,FileMode.Open,FileAccess.Read,FileShare.ReadWrite|FileShare.Delete))
        using(var reader=new StreamReader(stream,System.Text.Encoding.UTF8,true)) return reader.ReadToEnd();
    }
    public static string Resolve(string applicationDirectory) {
        string root = Path.GetFullPath(applicationDirectory);
        string file = Path.Combine(root, "data-directory.txt");
        string configured = File.Exists(file) ? ReadSharedText(file).Trim().TrimStart('\uFEFF') : "data";
        if (String.IsNullOrWhiteSpace(configured)) configured = "data";
        if (!Path.IsPathRooted(configured)) return Path.GetFullPath(Path.Combine(root, configured));
        // Reject drive-relative forms such as D:cache, which depend on process state.
        if (configured.Length < 3 || (configured[1] == ':' && configured[2] != '\\' && configured[2] != '/'))
            throw new IOException("数据路径必须是完整路径，或相对程序文件夹的路径。");
        return Path.GetFullPath(configured);
    }

    public static void CheckWritable(string directory) {
        try {
            Directory.CreateDirectory(directory);
            string probe = Path.Combine(directory, ".write-check-" + Guid.NewGuid().ToString("N"));
            using (var stream = new FileStream(probe, FileMode.CreateNew, FileAccess.Write, FileShare.None, 1, FileOptions.DeleteOnClose)) {
                stream.WriteByte(0);
            }
        } catch (Exception ex) {
            throw new IOException("无法写入数据目录：\n" + directory +
                "\n\n请将完整程序文件夹解压到 D 盘等可写位置，或在程序旁的 data-directory.txt 中填写可写的数据目录。应用不会改用 C 盘 AppData。", ex);
        }
    }
}
