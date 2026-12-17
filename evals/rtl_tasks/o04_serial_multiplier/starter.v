module multiplier (
    input  wire        clk,
    input  wire        rst,
    input  wire        start,
    input  wire [7:0]  a,
    input  wire [7:0]  b,
    output reg  [15:0] product,
    output reg         done
);
    always @(posedge clk) begin
        if (rst) begin
            product <= 16'd0;
            done    <= 1'b0;
        end else begin
            done <= start;
            if (start)
                product <= a * b;
        end
    end
endmodule
