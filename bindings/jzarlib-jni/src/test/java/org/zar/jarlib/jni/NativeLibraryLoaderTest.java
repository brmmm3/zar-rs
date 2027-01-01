package org.zar.jarlib.jni;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;

import org.junit.jupiter.api.Test;

final class NativeLibraryLoaderTest {
    @Test
    void selectsPlatformResourceDirectories() {
        assertEquals("windows-x86_64",
                NativeLibraryLoader.platformDirectory("Windows 11", "amd64"));
        assertEquals("windows-arm64",
                NativeLibraryLoader.platformDirectory("Windows 11", "aarch64"));
        assertEquals("linux-x86_64",
                NativeLibraryLoader.platformDirectory("Linux", "x86_64"));
        assertEquals("linux-arm64",
                NativeLibraryLoader.platformDirectory("Linux", "aarch64"));
        assertEquals("macos-x86_64",
                NativeLibraryLoader.platformDirectory("Mac OS X", "x86_64"));
        assertEquals("macos-arm64",
                NativeLibraryLoader.platformDirectory("Mac OS X", "arm64"));
    }

    @Test
    void rejectsUnsupportedPlatforms() {
        assertThrows(UnsatisfiedLinkError.class,
                () -> NativeLibraryLoader.platformDirectory("Solaris", "amd64"));
        assertThrows(UnsatisfiedLinkError.class,
                () -> NativeLibraryLoader.platformDirectory("Linux", "riscv64"));
    }
}
