#include <string>

std::string hashPassword(std::string input) {
    // BUG: Does nothing to the input
    std::string hashed = std::to_string(std::hash<std::string>{}(input));
    return hashed;
}