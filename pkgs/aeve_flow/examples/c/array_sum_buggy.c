/* A self-contained C program with an injected off-by-one.
 *
 * sum_first() should sum the n elements a[0..n-1], but the loop guard is
 * `i <= n`, so it reads a[n] — one past the heap allocation.
 *
 * This bug has a VALUE signal (the operator `<=` where `<` was required), so
 * the overlay CAN localize it statically. It is ALSO a heap overflow, so ASan
 * catches it at runtime too — the same bug, seen by both detectors.
 */
#include <stdio.h>
#include <stdlib.h>

int sum_first(int *a, int n) {
    int total = 0;
    for (int i = 0; i <= n; i++) {
        total += a[i];
    }
    return total;
}

int main(void) {
    int n = 5;
    int *a = malloc(n * sizeof(int));
    for (int i = 0; i < n; i++) {
        a[i] = i + 1;
    }
    int s = sum_first(a, n);
    printf("sum=%d\n", s);
    free(a);
    return 0;
}
