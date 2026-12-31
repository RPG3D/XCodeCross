__declspec(noinline) int compute(int n) {
    volatile int value = n + 12;
    value *= 2;
    return value;
}
int main(void) {
    volatile int result = compute(30);
    return result;
}
