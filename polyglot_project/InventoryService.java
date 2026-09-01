public class InventoryService {
    public int stock = 100;
    
    public void processPurchase(int count) {
        // BUG: Adds to inventory instead of deducting
        this.stock = this.stock - count;
    }
}