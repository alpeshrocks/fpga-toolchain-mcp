module multiplier (
    input  wire        clk,
    input  wire        rst,
    input  wire        start,
    input  wire [7:0]  a,
    input  wire [7:0]  b,
    output reg  [15:0] product,
    output reg         done
);
    // Shift-and-add over eight cycles: one adder instead of an array multiplier.
    // `product` doubles as the accumulator (high half) and the multiplier (low half).
    reg [7:0] multiplicand;
    reg [3:0] remaining;

    wire [8:0] added = {1'b0, product[15:8]} + (product[0] ? {1'b0, multiplicand} : 9'd0);

    always @(posedge clk) begin
        if (rst) begin
            product      <= 16'd0;
            multiplicand <= 8'd0;
            remaining    <= 4'd0;
            done         <= 1'b0;
        end else begin
            done <= 1'b0;
            if (remaining != 4'd0) begin
                product   <= {added, product[7:1]};
                remaining <= remaining - 4'd1;
                done      <= (remaining == 4'd1);
            end else if (start) begin
                product      <= {8'd0, b};
                multiplicand <= a;
                remaining    <= 4'd8;
            end
        end
    end
endmodule
