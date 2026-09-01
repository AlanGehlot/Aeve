pub fn scale_image(width: i32, height: i32) -> i32 {
    // BUG: Divide by zero
    let aspect_ratio = width / height;
    return aspect_ratio;
}