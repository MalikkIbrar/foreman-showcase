# C/C++ Patterns

## Header Guard (Always Required)
```c
// mymodule.h
#ifndef MYMODULE_H
#define MYMODULE_H

typedef struct { int id; char name[64]; } Task;
Task task_create(int id, const char* name);
void task_free(Task* t);

#endif // MYMODULE_H
```

## Memory Management (C)
```c
// Always pair malloc with free
char* buf = malloc(256);
if (!buf) { perror("malloc"); return -1; }
// ... use buf ...
free(buf);
buf = NULL; // prevent use-after-free
```

## RAII Pattern (C++)
```cpp
class FileHandle {
    FILE* fp;
public:
    FileHandle(const char* path) : fp(fopen(path, "r")) {}
    ~FileHandle() { if (fp) fclose(fp); } // auto-cleanup
    bool valid() const { return fp != nullptr; }
};
```

## CMakeLists.txt
```cmake
cmake_minimum_required(VERSION 3.15)
project(MyApp)
set(CMAKE_C_STANDARD 11)
add_executable(myapp main.c utils.c)
target_include_directories(myapp PRIVATE include)
```

## Common Pitfalls
- Buffer overflow: always check bounds before strcpy/sprintf
- Forgetting to initialize pointers to NULL
- Double-free: set pointer to NULL after free
- Missing header guards causing multiple definition errors
