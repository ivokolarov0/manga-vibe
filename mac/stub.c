/* MangaVibe.app's program, Contents/MacOS/MangaVibe (issue #375). mac/make-app.py compiles it.

   It runs desktop/launcher.py on the app's own Python (Contents/Resources/python) inside this
   process, the way py2app's stub does. A shell script that exec'd python3 would leave a process
   whose program lies outside Contents/MacOS: macOS then doesn't treat it as MangaVibe.app, and
   since macOS 26 such a process gets no menu bar icon.

   What it sets up, as the shell script did:
   - PYTHONHOME: the app's Python, wherever the app is (Applications, Downloads, a translocated copy);
     PYTHONPATH from a terminal (conda, pyenv) is dropped
   - PYTHONPYCACHEPREFIX: bytecode goes to ~/Library/Caches/MangaVibe, never into the signed app
   - the arguments: -s launcher.py, then the app's own (without Finder's old -psn_... one)
   The launcher starts the app itself with Resources/python/bin/python3 (launcher.python_exe()). */
#include <dlfcn.h>
#include <limits.h>
#include <mach-o/dyld.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int fail(const char *what, const char *detail) {
    fprintf(stderr, "MangaVibe: %s: %s\n", what, detail ? detail : "");
    return 70;
}

int main(int argc, char **argv) {
    char exe[PATH_MAX], real[PATH_MAX], res[PATH_MAX + 32], home[PATH_MAX + 64], lib[PATH_MAX + 96];
    char launcher[PATH_MAX + 64], cache[PATH_MAX];
    uint32_t size = sizeof exe;
    if (_NSGetExecutablePath(exe, &size) != 0)
        return fail("can't find its own program", "its path is too long");
    if (realpath(exe, real) == NULL)
        return fail("can't find its own program", exe);
    char *slash = strrchr(real, '/');  /* .../MangaVibe.app/Contents/MacOS/MangaVibe */
    if (slash == NULL)
        return fail("odd program path", real);
    *slash = '\0';
    snprintf(res, sizeof res, "%s/../Resources", real);
    if (realpath(res, exe) == NULL)
        return fail("no Contents/Resources", res);
    snprintf(home, sizeof home, "%s/python", exe);
    snprintf(lib, sizeof lib, "%s/python/lib/libpython3.12.dylib", exe);
    snprintf(launcher, sizeof launcher, "%s/launcher.py", exe);

    setenv("PYTHONHOME", home, 1);
    unsetenv("PYTHONPATH");
    unsetenv("PYTHONEXECUTABLE");
    const char *user_home = getenv("HOME");
    if (getenv("PYTHONPYCACHEPREFIX") == NULL && user_home != NULL) {
        snprintf(cache, sizeof cache, "%s/Library/Caches/MangaVibe/pycache", user_home);
        setenv("PYTHONPYCACHEPREFIX", cache, 1);
    }

    void *python = dlopen(lib, RTLD_NOW | RTLD_GLOBAL);
    if (python == NULL)
        return fail("can't load its Python", dlerror());
    int (*py_main)(int, char **) = (int (*)(int, char **))dlsym(python, "Py_BytesMain");
    if (py_main == NULL)
        return fail("its Python has no Py_BytesMain", dlerror());

    char **args = calloc((size_t)argc + 3, sizeof(char *));
    if (args == NULL)
        return fail("out of memory", NULL);
    int n = 0;
    args[n++] = argv[0];
    args[n++] = "-s";  /* no user site-packages (pip install --user) */
    args[n++] = launcher;
    for (int i = 1; i < argc; i++)
        if (strncmp(argv[i], "-psn_", 5) != 0)
            args[n++] = argv[i];
    args[n] = NULL;
    return py_main(n, args);
}
