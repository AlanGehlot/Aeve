class App {
    fun getStatusMessage(success: Boolean): String {
        // BUG: Always returns Error
        return if (success) "Success" else "Error"
    }
}