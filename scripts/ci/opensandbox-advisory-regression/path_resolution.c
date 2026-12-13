/* Defensive source-level test: only inert files within a disposable directory. */
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
#include "fileutils.h"

static void require(int condition, const char *message)
{
    if (!condition) {
        fprintf(stderr, "%s (errno=%d: %s)\n", message, errno, strerror(errno));
        exit(EXIT_FAILURE);
    }
}

static void rejected(int fd, int expected, const char *message)
{
    int actual = errno;
    if (fd >= 0) close(fd);
    errno = actual;
    require(fd == -1 && actual == expected, message);
}

static void ordinary(int fd, const char *message)
{
    char value = 0;
    require(fd >= 0, message);
    int descriptor_flags = fcntl(fd, F_GETFD);
    require(descriptor_flags >= 0, "descriptor flags query failed");
    require((descriptor_flags & FD_CLOEXEC) != 0, "close-on-exec missing");
    require(read(fd, &value, 1) == 1 && value == 'x', "wrong fixture content");
    require(close(fd) == 0, "close failed");
}

int main(void)
{
    int flags = O_RDONLY | O_CLOEXEC;
    require(getuid() != 0 && geteuid() != 0, "test must be nonroot");
    require(mkdir("tree", 0700) == 0 && mkdir("tree/dir", 0700) == 0, "fixture directories");
    int fd = open("tree/dir/file", O_CREAT | O_EXCL | O_WRONLY | O_CLOEXEC, 0600);
    require(fd >= 0 && write(fd, "x", 1) == 1 && close(fd) == 0, "fixture file");
    require(symlink("dir", "tree/linkdir") == 0 && symlink("dir/file", "tree/linkfile") == 0,
            "fixture links");
    fd = open("outside", O_CREAT | O_EXCL | O_WRONLY | O_CLOEXEC, 0600);
    require(fd >= 0 && write(fd, "x", 1) == 1 && close(fd) == 0, "outside fixture");
    ordinary(ul_open_no_symlinks("tree/dir/file", flags, 0), "ordinary path rejected");
    rejected(ul_open_no_symlinks("tree/linkdir/file", flags, 0), ELOOP, "intermediate symlink admitted");
    rejected(ul_open_no_symlinks("tree/linkfile", flags, 0), ELOOP, "final symlink admitted");
    rejected(ul_open_no_symlinks("tree/missing", flags, 0), ENOENT, "missing file not rejected");
    int dir = open("tree", O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    require(dir >= 0, "open fixture directory");
    ordinary(ul_openat_resolve(dir, "dir/file", flags, 0, RESOLVE_BENEATH | RESOLVE_NO_SYMLINKS),
             "ordinary beneath path rejected");
    rejected(ul_openat_resolve(dir, "../outside", flags, 0, RESOLVE_BENEATH | RESOLVE_NO_SYMLINKS),
             EXDEV, "path outside directory admitted");
    rejected(ul_openat_resolve(dir, "linkdir/file", flags, 0, RESOLVE_BENEATH | RESOLVE_NO_SYMLINKS),
             ELOOP, "beneath intermediate symlink admitted");
    require(close(dir) == 0, "close directory");
    puts("restricted_path_helper_regression_verified");
    return EXIT_SUCCESS;
}
