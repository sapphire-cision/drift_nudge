/* Launches /usr/bin/python3 with the given args. launchd runs this binary, so macOS treats it as the
   responsible process: Full Disk Access granted to THIS file covers the Python scripts it starts. */
#include <stdio.h>
#include <unistd.h>
int main(int argc, char *argv[]) {
    if (argc < 2) { fprintf(stderr, "usage: %s script.py [args...]\n", argv[0]); return 2; }
    argv[0] = "/usr/bin/python3";
    execv(argv[0], argv);
    perror("execv /usr/bin/python3");
    return 1;
}
