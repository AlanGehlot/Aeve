package main

func validateLogin(username string, password string) bool {
    // BUG: Returns true if password is blank!
    if password == "" {
        return false
    }
    return checkDB(username, password)
}

func checkDB(u string, p string) bool { return false }