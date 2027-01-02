package org.zar.jarlib.jni;

import java.io.IOException;
import java.io.InputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.util.Locale;

/** Loads development or JAR-bundled JNI libraries. */
final class NativeLibraryLoader {
    private NativeLibraryLoader() {}

    static void load() {
        Path development = Paths.get(
                "target", "native", System.mapLibraryName("zarlib_jni"))
                .toAbsolutePath().normalize();
        if (Files.isRegularFile(development)) {
            System.load(development.toString());
            return;
        }
        try {
            loadEmbedded();
        } catch (IOException exception) {
            throw new ExceptionInInitializerError(exception);
        }
    }

    private static void loadEmbedded() throws IOException {
        String platform = platformDirectory(
                System.getProperty("os.name"), System.getProperty("os.arch"));
        Path directory = Files.createTempDirectory("jzarlib-jni-");
        directory.toFile().deleteOnExit();
        Path czarlib = extract(platform, System.mapLibraryName("czarlib"), directory);
        Path jni = extract(platform, System.mapLibraryName("zarlib_jni"), directory);
        System.load(czarlib.toString());
        System.load(jni.toString());
    }

    private static Path extract(String platform, String library, Path directory)
            throws IOException {
        String resource = "/native/" + platform + "/" + library;
        try (InputStream stream = NativeLibraryLoader.class.getResourceAsStream(resource)) {
            if (stream == null) {
                throw new UnsatisfiedLinkError("Missing native resource " + resource
                        + "; set -Dzar.jni.library=/absolute/path/to/the/JNI/library");
            }
            Path target = directory.resolve(library);
            Files.copy(stream, target);
            target.toFile().deleteOnExit();
            return target;
        }
    }

    static String platformDirectory(String osName, String osArch) {
        String os = osName.toLowerCase(Locale.ROOT);
        String arch = osArch.toLowerCase(Locale.ROOT);
        String architecture = switch (arch) {
            case "amd64", "x86_64", "x64" -> "x86_64";
            case "aarch64", "arm64" -> "arm64";
            default -> throw new UnsatisfiedLinkError(
                    "Unsupported Java architecture: " + osArch);
        };
        String platform;
        if (os.contains("windows")) {
            platform = "windows";
        } else if (os.contains("linux")) {
            platform = "linux";
        } else if (os.contains("mac") || os.contains("darwin")) {
            platform = "macos";
        } else {
            throw new UnsatisfiedLinkError("Unsupported Java operating system: " + osName);
        }
        return platform + "-" + architecture;
    }
}
