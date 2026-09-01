section .text
    global _start

_start:
    mov eax, 4
    mov ebx, 1
    int 0x80

_exit:
    mov eax, 1
    int 0x80
