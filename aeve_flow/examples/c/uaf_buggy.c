/* A self-contained C program with a use-after-free.
 *
 * first_after_free() frees the array and then reads from it. There is NO value
 * signal and NO missing/extra call — the code is structurally identical to
 * correct code; only the ORDER (free before use) is wrong, and lifetime is not
 * something an intent-vs-code overlay can see.
 *
 * So the overlay is blind to this by design. ASan is not: it reports a
 * heap-use-after-free with the exact file:line, which is the localization the
 * fixer would need.
 */
#include <stdio.h>
#include <stdlib.h>

int first_after_free(int *a) {
    free(a);
    return a[0];
}

int main(void) {
    int *a = malloc(3 * sizeof(int));
    a[0] = 42;
    int x = first_after_free(a);
    printf("x=%d\n", x);
    return 0;
}
