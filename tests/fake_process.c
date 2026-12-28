/* A stand-in for a browser, server or application in the tests.
 *
 * It sleeps until it is stopped, and at most FAKE_SECONDS (default 120), so that
 * a failed test leaves nothing behind. FAKE_CHILD is a command to start as a child.
 * FAKE_IGNORE_TERM makes it ignore SIGTERM.
 */
#include <signal.h>
#include <stdlib.h>
#include <unistd.h>

int main(void) {
    char *child = getenv("FAKE_CHILD"), *seconds = getenv("FAKE_SECONDS");
    if (getenv("FAKE_IGNORE_TERM")) signal(SIGTERM, SIG_IGN);
    if (child) {
        unsetenv("FAKE_CHILD");
        if (fork() == 0) {
            execl("/bin/sh", "sh", "-c", child, (char *)0);
            _exit(1);
        }
    }
    alarm(seconds ? atoi(seconds) : 120);
    for (;;) pause();
}
